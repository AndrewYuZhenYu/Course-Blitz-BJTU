from __future__ import annotations

import asyncio
import random
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from .bjtu_client import (
    AuthExpiredError,
    BjtuClient,
    BjtuRequestError,
    build_remains_url,
)
from .models import BJTU_SELECT_URL, AlertEvent, CourseRecord, WatchItem, now_iso
from .notifier import NotificationDispatcher
from .storage import StateStore


def _norm_class_no(val: str) -> str:
    s = val.strip()
    if not s:
        return ""
    stripped = s.lstrip("0")
    return stripped if stripped else "0"


def match_record_for_item(
    item: WatchItem, records: list[CourseRecord]
) -> Optional[CourseRecord]:
    """
    Matches the best CourseRecord for a WatchItem:
    - If item specifies course_code, prioritize exact course_code matches.
    - If item specifies class_no, require exact (zero-padded agnostic) class_no match.
    - If item specifies teacher and no exact class_no, prefer matching teacher.
    - If multiple classes match (e.g. monitoring whole course without class_no),
      pick the one with the highest ug_remains so any release is caught immediately!
    """
    candidates: list[CourseRecord] = []
    target_code = item.course_code.strip().upper()
    target_cls = _norm_class_no(item.class_no)
    target_teacher = item.teacher.strip().lower()
    target_query = item.query_kch.strip().lower()

    for rec in records:
        if target_code and rec.course_code.upper() != target_code:
            continue
        if not target_code and target_query:
            if (
                target_query not in rec.course_code.lower()
                and target_query not in rec.course_name.lower()
                and target_query not in rec.raw_title.lower()
            ):
                continue
        if target_cls and _norm_class_no(rec.class_no) != target_cls:
            continue
        if not target_cls and target_teacher and target_teacher not in rec.teacher.lower():
            continue
        candidates.append(rec)

    if not candidates:
        return None

    # Prefer records with positive undergraduate remains, then highest ug_remains
    candidates.sort(key=lambda r: (r.ug_remains > 0, r.ug_remains), reverse=True)
    return candidates[0]


class CourseMonitorEngine:
    def __init__(
        self,
        store: StateStore,
        client: BjtuClient,
        notifier: NotificationDispatcher,
    ) -> None:
        self.store = store
        self.client = client
        self.notifier = notifier

        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._wake_event = asyncio.Event()
        self._subscribers: set[asyncio.Queue] = set()

        self.cycle_count: int = 0
        self.last_cycle_at: Optional[str] = None
        self.auth_status: str = "unknown"  # unknown | ok | expired | demo
        self._auth_alert_sent: bool = False
        self._last_alert_ts: dict[str, float] = {}

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def broadcast(self, event_type: str, data: Any) -> None:
        payload = {"type": event_type, "data": data}
        dead: list[asyncio.Queue] = []
        for q in self._subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def _log(self, level: str, message: str) -> None:
        entry = self.store.add_log(level, message)
        self.broadcast("log", entry.model_dump())

    def get_status_snapshot(self) -> dict[str, Any]:
        settings = self.store.get_settings()
        items = self.store.list_watchlist()
        active_count = sum(1 for x in items if x.enabled)
        available_count = sum(
            1 for x in items if x.enabled and (x.last_ug_remains or 0) > 0
        )
        auth_state = (
            "demo"
            if settings.demo_mode
            else (
                "missing"
                if not settings.cookie.strip()
                else self.auth_status
            )
        )
        return {
            "running": self.is_running,
            "cycle_count": self.cycle_count,
            "last_cycle_at": self.last_cycle_at,
            "auth_status": auth_state,
            "demo_mode": settings.demo_mode,
            "poll_interval_sec": settings.poll_interval_sec,
            "watchlist_count": len(items),
            "active_count": active_count,
            "available_count": available_count,
        }

    def start(self) -> None:
        if self.is_running:
            return
        self._running = True
        self._auth_alert_sent = False
        self._wake_event.clear()
        self._task = asyncio.create_task(self._loop())
        self._log("success", "监控引擎已启动，开始实时轮询自选课池。")
        self.broadcast("status", self.get_status_snapshot())

    def stop(self) -> None:
        self._running = False
        self._wake_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        self._log("warn", "监控引擎已暂停。")
        self.broadcast("status", self.get_status_snapshot())

    def trigger_immediate_poll(self) -> None:
        self._wake_event.set()

    async def _loop(self) -> None:
        try:
            while self._running:
                await self.poll_once()
                settings = self.store.get_settings()
                jitter = random.uniform(
                    -settings.poll_jitter_sec, settings.poll_jitter_sec
                )
                sleep_sec = max(2.0, settings.poll_interval_sec + jitter)
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=sleep_sec)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            return

    async def poll_once(self) -> dict[str, Any]:
        settings = self.store.get_settings()
        items = self.store.list_watchlist()
        enabled_items = [x for x in items if x.enabled]

        if not enabled_items:
            self.last_cycle_at = now_iso()
            self.broadcast("status", self.get_status_snapshot())
            return {"checked": 0, "alerts": 0}

        self.cycle_count += 1
        checked_at = now_iso()
        alerts_triggered = 0
        request_count = 0

        # 1) Optional fast path: scan selects/ page in 1 single request for all watchlist items
        remaining_items: list[WatchItem] = list(enabled_items)
        matched_pairs: list[tuple[WatchItem, CourseRecord]] = []

        if settings.check_selects_page and not settings.demo_mode:
            try:
                selects_records = await self.client.query_selects(cookie=settings.cookie)
                request_count += 1
                self.auth_status = "ok"
                self._auth_alert_sent = False
                still_unmatched: list[WatchItem] = []
                for item in remaining_items:
                    rec = match_record_for_item(item, selects_records)
                    if rec is not None:
                        matched_pairs.append((item, rec))
                    else:
                        still_unmatched.append(item)
                remaining_items = still_unmatched
            except AuthExpiredError as exc:
                self.auth_status = "expired"
                for item in enabled_items:
                    item.status = "auth_expired"
                    item.last_error = str(exc)
                    item.last_checked_at = checked_at
                    self.store.save_watch_item(item)
                self._log("error", f"认证失败: {exc}")
                if not self._auth_alert_sent:
                    self._auth_alert_sent = True
                    await self.notifier.dispatch(
                        cfg=settings.notifications,
                        title="⚠️ BJTU 选课监控：Cookie 已失效",
                        subtitle="请重新登录教务系统并更新 Cookie",
                        body="监控请求已被教务系统拦截，请及时刷新 Cookie 以恢复放课提醒。",
                        remains_url=BJTU_SELECT_URL,
                        allow_auto_open=False,
                    )
                self.broadcast("watchlist", [x.model_dump() for x in self.store.list_watchlist()])
                self.broadcast("status", self.get_status_snapshot())
                return {"checked": 0, "alerts": 0, "error": str(exc)}
            except BjtuRequestError as exc:
                self._log("warn", f"网上选课页(selects)扫描失败，回退至余量查询页: {exc}")

        # 2) Fallback / Demo mode: query remains/ deduplicated by (query_kch, jsh_filter)
        groups: dict[tuple[str, str], list[WatchItem]] = {}
        for item in remaining_items:
            kch_key = (item.course_code or item.query_kch).strip()
            jsh_key = "" if item.course_code else item.teacher.strip()
            groups.setdefault((kch_key, jsh_key), []).append(item)

        for (kch_key, jsh_key), group_items in groups.items():
            try:
                records = await self.client.query_remains(
                    cookie=settings.cookie,
                    kch=kch_key,
                    jsh=jsh_key,
                    demo_mode=settings.demo_mode,
                )
                request_count += 1
                self.auth_status = "demo" if settings.demo_mode else "ok"
                self._auth_alert_sent = False
            except AuthExpiredError as exc:
                self.auth_status = "expired"
                for item in group_items:
                    item.status = "auth_expired"
                    item.last_error = str(exc)
                    item.last_checked_at = checked_at
                    self.store.save_watch_item(item)
                self._log("error", f"认证失败: {exc}")
                if not self._auth_alert_sent:
                    self._auth_alert_sent = True
                    await self.notifier.dispatch(
                        cfg=settings.notifications,
                        title="⚠️ BJTU 选课监控：Cookie 已失效",
                        subtitle="请重新登录教务系统并更新 Cookie",
                        body="监控请求已被教务系统拦截，请及时刷新 Cookie 以恢复放课提醒。",
                        remains_url=build_remains_url(kch=kch_key),
                        allow_auto_open=False,
                    )
                self.broadcast("watchlist", [x.model_dump() for x in self.store.list_watchlist()])
                self.broadcast("status", self.get_status_snapshot())
                return {"checked": 0, "alerts": 0, "error": str(exc)}
            except BjtuRequestError as exc:
                for item in group_items:
                    item.status = "error"
                    item.last_error = str(exc)
                    item.last_checked_at = checked_at
                    self.store.save_watch_item(item)
                self._log("warn", f"查询 [{kch_key}] 失败: {exc}")
                continue

            for item in group_items:
                rec = match_record_for_item(item, records)
                if rec is None:
                    item.last_checked_at = checked_at
                    item.last_error = ""
                    item.status = "not_found"
                    self.store.save_watch_item(item)
                else:
                    matched_pairs.append((item, rec))

            if len(groups) > 1:
                await asyncio.sleep(0.25)

        # 3) Evaluate all matched records & dispatch alerts / auto-select
        for item, rec in matched_pairs:
            item.last_checked_at = checked_at
            item.last_error = ""

            if not item.course_code and rec.course_code:
                item.course_code = rec.course_code
            if not item.course_name and rec.course_name:
                item.course_name = rec.course_name
            if not item.class_no and rec.class_no:
                item.class_no = rec.class_no
            if not item.teacher and rec.teacher:
                item.teacher = rec.teacher
            if not item.schedule and rec.schedule:
                item.schedule = rec.schedule
            if not item.college and rec.college:
                item.college = rec.college
            if not item.restriction and rec.restriction:
                item.restriction = rec.restriction
            if not item.hours_credits and rec.hours_credits:
                item.hours_credits = rec.hours_credits

            prev = item.last_ug_remains
            curr = rec.ug_remains
            item.prev_ug_remains = prev
            item.last_ug_remains = curr
            if rec.ug_capacity > 0 or item.last_ug_capacity is None:
                item.last_ug_capacity = rec.ug_capacity
            if rec.pg_remains:
                item.last_pg_remains = rec.pg_remains
            item.history = (item.history + [curr])[-20:]
            item.status = "available" if curr > 0 else "watching"

            should_alert = False
            if curr > 0:
                now_ts = time.monotonic()
                last_ts = self._last_alert_ts.get(item.id, 0.0)
                just_opened = prev is None or prev <= 0
                increased = prev is not None and curr > prev
                cooldown_passed = (now_ts - last_ts) >= settings.alert_cooldown_sec
                if just_opened or increased or cooldown_passed:
                    should_alert = True
                    self._last_alert_ts[item.id] = now_ts

            if should_alert:
                alerts_triggered += 1
                item.alert_count += 1
                item.last_alerted_at = checked_at
                self.store.save_watch_item(item)

                auto_url = ""
                if settings.notifications.auto_select_submit:
                    code_part = item.course_code or item.query_kch
                    cls_part = item.class_no or ""
                    auto_url = f"{BJTU_SELECT_URL}#auto_select={code_part}:{cls_part}"

                title = f"🚨 放课啦！{item.course_name or item.query_kch} 余量 {curr}"
                subtitle = (
                    f"{item.course_code} 课序号:{item.class_no or '-'} | "
                    f"本科生余量 {curr}/{item.last_ug_capacity or rec.ug_capacity}"
                )
                extra_hint = "（已触发自动勾选并提交，请前往浏览器完成人工确认！）" if auto_url else ""
                body = f"教师: {item.teacher or '未知'} | {item.schedule or ''} {extra_hint}".strip(" |")
                channels = await self.notifier.dispatch(
                    cfg=settings.notifications,
                    title=title,
                    subtitle=subtitle,
                    body=body,
                    remains_url=rec.remains_url,
                    allow_auto_open=True,
                    open_url_override=auto_url,
                )
                event = AlertEvent(
                    id=uuid.uuid4().hex[:10],
                    item_id=item.id,
                    course_code=item.course_code or item.query_kch,
                    course_name=item.course_name or item.query_kch,
                    class_no=item.class_no,
                    teacher=item.teacher,
                    ug_remains=curr,
                    ug_capacity=item.last_ug_capacity or rec.ug_capacity,
                    prev_ug_remains=prev,
                    remains_url=auto_url or rec.remains_url,
                    timestamp=checked_at,
                    channels_sent=channels,
                )
                self.store.record_alert(event)
                self._log(
                    "alert",
                    f"放课警报！[{event.course_code} {event.course_name} {event.class_no}] "
                    f"本科生课余量: {prev if prev is not None else '-'} → {curr} "
                    f"（已推送: {', '.join(channels) if channels else '前端页面'}）",
                )
                self.broadcast("alert", event.model_dump())
            else:
                self.store.save_watch_item(item)

        self.last_cycle_at = checked_at
        if alerts_triggered == 0:
            self._log(
                "info",
                f"第 #{self.cycle_count} 轮巡检完成：检测 {len(enabled_items)} 门自选课（{request_count} 次请求），暂无本科生余量。",
            )

        self.broadcast("watchlist", [x.model_dump() for x in self.store.list_watchlist()])
        self.broadcast("status", self.get_status_snapshot())
        return {"checked": len(enabled_items), "alerts": alerts_triggered}
