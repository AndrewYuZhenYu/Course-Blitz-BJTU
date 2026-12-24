from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field

MAX_WATCHLIST_CAPACITY = 20

BJTU_REMAINS_BASE_URL = "https://aa.bjtu.edu.cn/course_selection/courseselecttask/remains/"
BJTU_SELECT_URL = "https://aa.bjtu.edu.cn/course_selection/courseselecttask/selects/"


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class CourseRecord(BaseModel):
    seq: str = ""
    raw_title: str = ""
    course_tag: str = ""
    course_code: str = ""
    course_name: str = ""
    class_no: str = ""
    college: str = ""
    ug_capacity: int = 0
    ug_remains: int = 0
    pg_capacity: int = 0
    pg_remains: int = 0
    restriction: str = ""
    hours_credits: str = ""
    exam_type: str = ""
    teacher: str = ""
    schedule: str = ""
    remains_url: str = ""


class WatchItem(BaseModel):
    id: str
    query_kch: str = Field(..., description="课程号或课程名称关键词，用于查询 kch 参数")
    course_code: str = ""
    course_name: str = ""
    class_no: str = ""
    teacher: str = ""
    schedule: str = ""
    college: str = ""
    restriction: str = ""
    hours_credits: str = ""
    enabled: bool = True
    note: str = ""
    last_ug_remains: Optional[int] = None
    last_ug_capacity: Optional[int] = None
    prev_ug_remains: Optional[int] = None
    last_pg_remains: Optional[int] = None
    last_checked_at: Optional[str] = None
    last_alerted_at: Optional[str] = None
    alert_count: int = 0
    status: Literal[
        "idle", "watching", "available", "not_found", "paused", "error", "auth_expired"
    ] = "idle"
    last_error: str = ""
    history: list[int] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class WatchItemCreate(BaseModel):
    query_kch: str = Field(..., min_length=1, max_length=100)
    course_code: str = ""
    course_name: str = ""
    class_no: str = ""
    teacher: str = ""
    schedule: str = ""
    college: str = ""
    restriction: str = ""
    hours_credits: str = ""
    note: str = ""
    enabled: bool = True


class WatchItemUpdate(BaseModel):
    enabled: Optional[bool] = None
    note: Optional[str] = None
    class_no: Optional[str] = None
    teacher: Optional[str] = None


class NotificationSettings(BaseModel):
    macos_popup: bool = True
    macos_sound: bool = True
    macos_sound_name: str = "Glass"
    browser_sound: bool = True
    auto_open_browser: bool = True
    auto_open_target: Literal["remains", "select"] = "remains"
    auto_select_submit: bool = False
    bark_url: str = ""
    bark_call: bool = True
    serverchan_key: str = ""
    webhook_url: str = ""
    webhook_type: Literal["auto", "feishu", "dingtalk", "wecom", "custom"] = "auto"
    email_enabled: bool = False
    email_preset: Literal["qq", "163", "126", "gmail", "outlook", "custom"] = "qq"
    smtp_host: str = "smtp.qq.com"
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_use_ssl: bool = True
    smtp_user: str = ""
    smtp_password: str = ""
    email_to: str = ""


class AppSettings(BaseModel):
    cookie: str = ""
    demo_mode: bool = False
    check_selects_page: bool = True
    poll_interval_sec: int = Field(default=8, ge=3, le=300)
    poll_jitter_sec: int = Field(default=2, ge=0, le=30)
    alert_cooldown_sec: int = Field(default=60, ge=5, le=3600)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)


class AlertEvent(BaseModel):
    id: str
    item_id: str
    course_code: str
    course_name: str
    class_no: str
    teacher: str
    ug_remains: int
    ug_capacity: int
    prev_ug_remains: Optional[int] = None
    remains_url: str
    timestamp: str = Field(default_factory=now_iso)
    channels_sent: list[str] = Field(default_factory=list)


class LogEntry(BaseModel):
    timestamp: str = Field(default_factory=now_iso)
    level: Literal["info", "success", "warn", "error", "alert"] = "info"
    message: str


class CookieInput(BaseModel):
    raw_input: str
