from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .bjtu_client import (
    AuthExpiredError,
    BjtuClient,
    BjtuRequestError,
    build_remains_url,
    extract_cookie_from_input,
)
from .models import (
    MAX_WATCHLIST_CAPACITY,
    AppSettings,
    CookieInput,
    NotificationSettings,
    WatchItemCreate,
    WatchItemUpdate,
)
from .monitor import CourseMonitorEngine
from .notifier import NotificationDispatcher, activate_chrome_macos, send_email_notification
from .storage import StateStore

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"

store = StateStore()
bjtu_client = BjtuClient()
notifier = NotificationDispatcher()
monitor = CourseMonitorEngine(store=store, client=bjtu_client, notifier=notifier)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    monitor.stop()


app = FastAPI(title="BJTU 选课战役 · 本科生课余量自选监控台", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://aa.bjtu.edu.cn", "http://127.0.0.1:8765", "http://localhost:8765"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found")
    return FileResponse(index_path)


@app.get("/api/state")
async def get_state():
    return {
        "capacity": MAX_WATCHLIST_CAPACITY,
        "status": monitor.get_status_snapshot(),
        "settings": store.get_settings().model_dump(),
        "watchlist": [x.model_dump() for x in store.list_watchlist()],
        "alerts": [a.model_dump() for a in store.list_alerts(50)],
        "logs": [l.model_dump() for l in store.list_logs(80)],
    }


@app.get("/api/events")
async def stream_events(request: Request):
    queue = monitor.subscribe()

    async def event_generator():
        try:
            init_payload = {
                "type": "status",
                "data": monitor.get_status_snapshot(),
            }
            yield f"data: {json.dumps(init_payload, ensure_ascii=False)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            monitor.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/search")
async def search_courses(
    kch: str = Query(default="", description="课程号或课程名称"),
    jsh: str = Query(default="", description="教师姓名"),
):
    if not kch.strip() and not jsh.strip():
        raise HTTPException(status_code=400, detail="请至少输入课程号/课程名称或教师姓名。")

    settings = store.get_settings()
    try:
        records = await bjtu_client.query_remains(
            cookie=settings.cookie,
            kch=kch.strip(),
            jsh=jsh.strip(),
            demo_mode=settings.demo_mode,
        )
        return {
            "count": len(records),
            "demo_mode": settings.demo_mode,
            "records": [r.model_dump() for r in records],
        }
    except AuthExpiredError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except BjtuRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/watchlist")
async def add_to_watchlist(payload: WatchItemCreate):
    try:
        item = store.add_watch_item(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    monitor._log(
        "success",
        f"已加入自选池: {item.course_code or item.query_kch} {item.course_name} "
        f"{('课序号:' + item.class_no) if item.class_no else '(全部课序号)'}",
    )
    monitor.broadcast("watchlist", [x.model_dump() for x in store.list_watchlist()])
    monitor.broadcast("status", monitor.get_status_snapshot())
    if monitor.is_running:
        monitor.trigger_immediate_poll()
    return item.model_dump()


@app.patch("/api/watchlist/{item_id}")
async def update_watchlist_item(item_id: str, patch: WatchItemUpdate):
    updated = store.update_watch_item(item_id, patch)
    if updated is None:
        raise HTTPException(status_code=404, detail="自选课程不存在。")
    monitor.broadcast("watchlist", [x.model_dump() for x in store.list_watchlist()])
    monitor.broadcast("status", monitor.get_status_snapshot())
    return updated.model_dump()


@app.delete("/api/watchlist/{item_id}")
async def remove_watchlist_item(item_id: str):
    item = store.get_item(item_id)
    if not store.remove_watch_item(item_id):
        raise HTTPException(status_code=404, detail="自选课程不存在。")
    if item:
        monitor._log("info", f"已移出自选池: {item.course_code or item.query_kch} {item.course_name}")
    monitor.broadcast("watchlist", [x.model_dump() for x in store.list_watchlist()])
    monitor.broadcast("status", monitor.get_status_snapshot())
    return {"ok": True}


@app.post("/api/monitor/start")
async def start_monitor():
    monitor.start()
    return monitor.get_status_snapshot()


@app.post("/api/monitor/stop")
async def stop_monitor():
    monitor.stop()
    return monitor.get_status_snapshot()


@app.post("/api/monitor/poll-now")
async def poll_now():
    result = await monitor.poll_once()
    return {"result": result, "status": monitor.get_status_snapshot()}


@app.put("/api/settings")
async def update_settings(new_settings: AppSettings):
    if new_settings.cookie.strip():
        new_settings.cookie = extract_cookie_from_input(new_settings.cookie)
    saved = store.update_settings(new_settings)
    if saved.demo_mode:
        monitor.auth_status = "demo"
    elif saved.cookie:
        monitor.auth_status = "unknown"
    monitor._log("info", "系统配置已更新。")
    monitor.broadcast("status", monitor.get_status_snapshot())
    return saved.model_dump()


@app.post("/api/cookie/verify")
async def verify_cookie(payload: CookieInput):
    cleaned = extract_cookie_from_input(payload.raw_input)
    if not cleaned:
        raise HTTPException(status_code=400, detail="未能从输入中解析出有效 Cookie。")
    ok, msg = await bjtu_client.verify_cookie(cleaned)
    if ok:
        settings = store.get_settings()
        settings.cookie = cleaned
        settings.demo_mode = False
        store.update_settings(settings)
        monitor.auth_status = "ok"
        monitor._log("success", msg)
        monitor.broadcast("status", monitor.get_status_snapshot())
    return {"ok": ok, "message": msg, "cookie_length": len(cleaned)}


@app.post("/api/notifications/test")
async def test_notifications(open_browser: bool = Query(default=False)):
    settings = store.get_settings()
    channels = await notifier.dispatch(
        cfg=settings.notifications,
        title="🔔 选课战役 · 测试放课警报",
        subtitle="C211004B 视频媒体创意设计 01 | 本科生余量 3/100",
        body="这是一条测试通知，说明你的放课提醒通道已就绪！",
        remains_url=build_remains_url(kch="C211004B"),
        allow_auto_open=open_browser,
    )
    monitor._log(
        "success",
        f"已发送测试通知，触达渠道: {', '.join(channels) if channels else '无（请检查通知开关）'}",
    )
    return {"ok": True, "channels": channels}


@app.post("/api/notifications/test-email")
async def test_email_notification(cfg: NotificationSettings):
    try:
        await send_email_notification(
            cfg=cfg,
            title="🚨 选课战役 · 放课邮件测试成功",
            subtitle="C211004B 视频媒体创意设计 01 | 本科生余量 3/100",
            body="恭喜！你的放课邮件提醒已配置成功，检测到余量后将在第一时间发送高优先级邮件给你。",
            remains_url=build_remains_url(kch="C211004B"),
        )
        monitor._log("success", f"测试邮件已发送至 {cfg.email_to or cfg.smtp_user}")
        return {"ok": True, "message": f"测试邮件发送成功！请检查 {cfg.email_to or cfg.smtp_user} 收件箱。"}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"邮件发送失败: {exc}") from exc


class DemoReleaseRequest(BaseModel):
    course_code: str = "C211004B"
    class_no: str = "01"
    ug_remains: int = 3


@app.post("/api/demo/simulate-release")
async def simulate_demo_release(payload: DemoReleaseRequest):
    settings = store.get_settings()
    if not settings.demo_mode:
        raise HTTPException(
            status_code=400, detail="请先开启「模拟演示模式」再测试模拟放课。"
        )
    bjtu_client.set_demo_remains(payload.course_code, payload.class_no, payload.ug_remains)
    result = await monitor.poll_once()
    return {"ok": True, "result": result}


@app.delete("/api/alerts")
async def clear_alerts():
    store.clear_alerts()
    return {"ok": True}


class AutoSelectReport(BaseModel):
    course_code: str
    class_no: str = ""
    submitted: bool = False
    message: str = ""


@app.post("/api/auto-select/report")
async def report_auto_select(report: AutoSelectReport):
    settings = store.get_settings()
    level = "alert" if report.submitted else "warn"
    monitor._log(
        level,
        f"[Chrome 选课助手] {report.course_code} {report.class_no}: {report.message}",
    )
    if report.submitted:
        await activate_chrome_macos()
        await notifier.dispatch(
            cfg=settings.notifications,
            title=f"✅ 已自动勾选并提交：{report.course_code} {report.class_no}",
            subtitle="请立即切到 Chrome 完成最后的人工授权确认！",
            body=report.message or "已在网上选课页自动勾选课程、滑到顶部并点击提交，等待你完成最终确认。",
            remains_url="https://aa.bjtu.edu.cn/course_selection/courseselecttask/selects/",
            allow_auto_open=False,
        )
    return {"ok": True}
