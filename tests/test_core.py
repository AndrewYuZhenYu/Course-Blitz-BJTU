from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from backend.bjtu_client import (
    AuthExpiredError,
    BjtuClient,
    extract_cookie_from_input,
    parse_course_title,
    parse_remains_html,
)
from backend.models import MAX_WATCHLIST_CAPACITY, WatchItemCreate
from backend.monitor import CourseMonitorEngine
from backend.notifier import NotificationDispatcher
from backend.storage import StateStore

SAMPLE_BJTU_HTML = """
<!DOCTYPE html>
<html>
<head><title>北京交通大学教学支撑平台</title></head>
<body>
  <h4>课堂课余量查询</h4>
  <table class="table">
    <tr>
      <th>序号</th>
      <th>课堂</th>
      <th>本科生选课容量</th>
      <th>本科生课余量</th>
      <th>研究生选课容量</th>
      <th>研究生课余量</th>
      <th>限选说明</th>
      <th>学时/学分</th>
      <th>考试类型</th>
      <th>上课教师</th>
      <th>时间地点</th>
    </tr>
    <tr>
      <td>1</td>
      <td>[本] C211004B 视频媒体创意设计 01 建设学院</td>
      <td>100</td>
      <td>0</td>
      <td>2</td>
      <td>2</td>
      <td>混合课堂，请...</td>
      <td>32.0 / 2.0</td>
      <td>考查</td>
      <td>易雨潇,史清源</td>
      <td>第01-11周 星期四 第6节 海淀西校区,思...</td>
    </tr>
  </table>
</body>
</html>
"""


def test_parse_course_title():
    tag, code, name, cls, college = parse_course_title(
        "[本] C211004B 视频媒体创意设计 01 建设学院"
    )
    assert tag == "[本]"
    assert code == "C211004B"
    assert name == "视频媒体创意设计"
    assert cls == "01"
    assert college == "建设学院"


def test_parse_remains_html_matches_bjtu_screenshot():
    records = parse_remains_html(SAMPLE_BJTU_HTML, query_kch="C211004B")
    assert len(records) == 1
    r = records[0]
    assert r.course_code == "C211004B"
    assert r.course_name == "视频媒体创意设计"
    assert r.class_no == "01"
    assert r.ug_capacity == 100
    assert r.ug_remains == 0
    assert r.pg_capacity == 2
    assert r.pg_remains == 2
    assert r.teacher == "易雨潇,史清源"


def test_parse_remains_html_detects_cas_login():
    cas_html = "<html><head><title>统一身份认证</title></head><body><input name='password'/></body></html>"
    with pytest.raises(AuthExpiredError):
        parse_remains_html(cas_html)


def test_extract_cookie_from_curl_and_raw():
    curl = """curl 'https://aa.bjtu.edu.cn/course_selection/courseselecttask/remains/?kch=C211004B' \\
      -H 'Accept: text/html' \\
      -b 'sessionid=abc123; csrftoken=xyz789'"""
    assert extract_cookie_from_input(curl) == "sessionid=abc123; csrftoken=xyz789"
    assert (
        extract_cookie_from_input("Cookie: sessionid=111; csrftoken=222")
        == "sessionid=111; csrftoken=222"
    )
    assert extract_cookie_from_input("sessionid=raw") == "sessionid=raw"


def test_watchlist_20_capacity_and_dedup(tmp_path: Path):
    store = StateStore(path=tmp_path / "state.json")
    for i in range(MAX_WATCHLIST_CAPACITY):
        store.add_watch_item(
            WatchItemCreate(
                query_kch=f"C100{i:03d}B",
                course_code=f"C100{i:03d}B",
                course_name=f"测试课程{i}",
                class_no="01",
            )
        )
    assert len(store.list_watchlist()) == 20

    # 21st must fail
    with pytest.raises(ValueError, match="最大容量上限"):
        store.add_watch_item(
            WatchItemCreate(query_kch="C999999B", course_code="C999999B", class_no="01")
        )

    # Remove one and verify duplicate rejection
    first_id = store.list_watchlist()[0].id
    assert store.remove_watch_item(first_id) is True
    with pytest.raises(ValueError, match="已在自选监控池中"):
        store.add_watch_item(
            WatchItemCreate(query_kch="C100001B", course_code="C100001B", class_no="01")
        )


def test_monitor_release_detection_and_cooldown(tmp_path: Path):
    store = StateStore(path=tmp_path / "state.json")
    settings = store.get_settings()
    settings.demo_mode = True
    settings.alert_cooldown_sec = 300
    store.update_settings(settings)

    store.add_watch_item(
        WatchItemCreate(
            query_kch="C211004B",
            course_code="C211004B",
            course_name="视频媒体创意设计",
            class_no="01",
        )
    )

    client = BjtuClient()
    notifier = NotificationDispatcher()
    notifier.dispatch = AsyncMock(return_value=["macOS弹窗", "警报提示音"])  # type: ignore[method-assign]
    engine = CourseMonitorEngine(store=store, client=client, notifier=notifier)

    # Poll 1: remains = 0 -> no alert
    res1 = asyncio.run(engine.poll_once())
    assert res1["alerts"] == 0
    assert notifier.dispatch.await_count == 0

    # Poll 2: remains jumps 0 -> 2 -> immediate alert!
    client.set_demo_remains("C211004B", "01", 2)
    res2 = asyncio.run(engine.poll_once())
    assert res2["alerts"] == 1
    assert notifier.dispatch.await_count == 1
    assert store.list_watchlist()[0].status == "available"

    # Poll 3: remains stays 2 within cooldown -> no duplicate alert
    res3 = asyncio.run(engine.poll_once())
    assert res3["alerts"] == 0
    assert notifier.dispatch.await_count == 1

    # Poll 4: remains increases 2 -> 5 -> immediate alert despite cooldown!
    client.set_demo_remains("C211004B", "01", 5)
    res4 = asyncio.run(engine.poll_once())
    assert res4["alerts"] == 1
    assert notifier.dispatch.await_count == 2


def test_fastapi_endpoints():
    from backend.main import app

    with TestClient(app) as tc:
        r = tc.get("/")
        assert r.status_code == 200
        assert "选课战役" in r.text

        st = tc.get("/api/state")
        assert st.status_code == 200
        body = st.json()
        assert body["capacity"] == 20
        assert "watchlist" in body


def test_email_notification_dispatch(monkeypatch):
    from unittest.mock import MagicMock
    from backend.models import NotificationSettings

    mock_smtp_instance = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_instance
    monkeypatch.setattr("backend.notifier.smtplib.SMTP_SSL", mock_smtp_cls)

    cfg = NotificationSettings(
        macos_popup=False,
        macos_sound=False,
        auto_open_browser=False,
        email_enabled=True,
        smtp_host="smtp.qq.com",
        smtp_port=465,
        smtp_use_ssl=True,
        smtp_user="student@qq.com",
        smtp_password="auth-code-123456",
        email_to="student@qq.com, backup@163.com",
    )

    dispatcher = NotificationDispatcher()
    channels = asyncio.run(
        dispatcher.dispatch(
            cfg=cfg,
            title="🚨 放课啦！视频媒体创意设计 余量 3",
            subtitle="C211004B 课序号:01 | 本科生余量 3/100",
            body="教师: 易雨潇,史清源",
            remains_url="https://aa.bjtu.edu.cn/course_selection/courseselecttask/remains/?kch=C211004B",
            allow_auto_open=False,
        )
    )

    assert "邮件通知" in channels
    mock_smtp_cls.assert_called_once_with("smtp.qq.com", 465, timeout=15)
    mock_smtp_instance.login.assert_called_once_with("student@qq.com", "auth-code-123456")
    args = mock_smtp_instance.sendmail.call_args[0]
    assert args[0] == "student@qq.com"
    assert args[1] == ["student@qq.com", "backup@163.com"]
    assert "X-Priority: 1" in args[2]
    assert "Importance: High" in args[2]


def test_parse_selects_html_checkbox_and_no_remains():
    from backend.bjtu_client import parse_selects_html

    sample_selects = """
    <html><head><title>北京交通大学教学支撑平台</title></head><body>
    <table>
      <tr>
        <td><input type="checkbox" name="task" value="123" /></td>
        <td>C312018B:口译 01 语传学院</td>
        <td>2</td>
        <td>1.5</td>
        <td>限选</td>
        <td>考查</td>
        <td>李婉玉</td>
        <td>第01-12周 星期四 第2节</td>
      </tr>
      <tr>
        <td>无余量</td>
        <td>C211004B:视频媒体创意设计 01 建设学院</td>
        <td>0</td>
        <td>2.0</td>
        <td>限选</td>
        <td>考查</td>
        <td>易雨潇,史清源</td>
        <td>第01-11周 星期四 第6节</td>
      </tr>
    </table>
    </body></html>
    """
    records = parse_selects_html(sample_selects)
    assert len(records) == 2
    assert records[0].course_code == "C312018B"
    assert records[0].class_no == "01"
    assert records[0].ug_remains == 2
    assert records[1].course_code == "C211004B"
    assert records[1].class_no == "01"
    assert records[1].ug_remains == 0
