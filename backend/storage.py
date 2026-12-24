from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Optional

from .models import (
    MAX_WATCHLIST_CAPACITY,
    AlertEvent,
    AppSettings,
    LogEntry,
    WatchItem,
    WatchItemCreate,
    WatchItemUpdate,
    now_iso,
)

DEFAULT_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "state.json"


class StateStore:
    def __init__(self, path: Path = DEFAULT_DATA_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.settings: AppSettings = AppSettings()
        self.watchlist: list[WatchItem] = []
        self.alerts: list[AlertEvent] = []
        self.logs: list[LogEntry] = []
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.path.exists():
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if "settings" in data:
                    self.settings = AppSettings.model_validate(data["settings"])
                if "watchlist" in data:
                    self.watchlist = [
                        WatchItem.model_validate(x) for x in data["watchlist"]
                    ][:MAX_WATCHLIST_CAPACITY]
                if "alerts" in data:
                    self.alerts = [AlertEvent.model_validate(x) for x in data["alerts"]][:100]
            except Exception:
                # Start clean if state file is corrupted
                pass

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "settings": self.settings.model_dump(),
                "watchlist": [item.model_dump() for item in self.watchlist],
                "alerts": [a.model_dump() for a in self.alerts[:100]],
            }
            tmp_path = self.path.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp_path, self.path)

    def get_settings(self) -> AppSettings:
        with self._lock:
            return self.settings.model_copy(deep=True)

    def update_settings(self, new_settings: AppSettings) -> AppSettings:
        with self._lock:
            self.settings = new_settings.model_copy(deep=True)
            self.save()
            return self.get_settings()

    def list_watchlist(self) -> list[WatchItem]:
        with self._lock:
            return [item.model_copy(deep=True) for item in self.watchlist]

    def get_item(self, item_id: str) -> Optional[WatchItem]:
        with self._lock:
            for item in self.watchlist:
                if item.id == item_id:
                    return item.model_copy(deep=True)
            return None

    def add_watch_item(self, data: WatchItemCreate) -> WatchItem:
        with self._lock:
            if len(self.watchlist) >= MAX_WATCHLIST_CAPACITY:
                raise ValueError(
                    f"自选监控池已达到最大容量上限（{MAX_WATCHLIST_CAPACITY} 门课程），请先移除不需要的课程。"
                )

            norm_kch = data.query_kch.strip()
            norm_code = data.course_code.strip().upper()
            norm_cls = data.class_no.strip()

            for existing in self.watchlist:
                same_code = (
                    norm_code
                    and existing.course_code.upper() == norm_code
                    and existing.class_no == norm_cls
                )
                same_query = (
                    not norm_code
                    and existing.query_kch.lower() == norm_kch.lower()
                    and existing.class_no == norm_cls
                    and existing.teacher == data.teacher.strip()
                )
                if same_code or same_query:
                    raise ValueError("该课程（及课序号）已在自选监控池中，无需重复添加。")

            item = WatchItem(
                id=uuid.uuid4().hex[:10],
                query_kch=norm_kch,
                course_code=norm_code,
                course_name=data.course_name.strip(),
                class_no=norm_cls,
                teacher=data.teacher.strip(),
                schedule=data.schedule.strip(),
                college=data.college.strip(),
                restriction=data.restriction.strip(),
                hours_credits=data.hours_credits.strip(),
                note=data.note.strip(),
                enabled=data.enabled,
                status="idle" if data.enabled else "paused",
                created_at=now_iso(),
            )
            self.watchlist.append(item)
            self.save()
            return item.model_copy(deep=True)

    def update_watch_item(
        self, item_id: str, patch: WatchItemUpdate
    ) -> Optional[WatchItem]:
        with self._lock:
            for idx, item in enumerate(self.watchlist):
                if item.id == item_id:
                    updated = item.model_copy(deep=True)
                    if patch.enabled is not None:
                        updated.enabled = patch.enabled
                        if not patch.enabled:
                            updated.status = "paused"
                        elif updated.status == "paused":
                            updated.status = "idle"
                    if patch.note is not None:
                        updated.note = patch.note.strip()
                    if patch.class_no is not None:
                        updated.class_no = patch.class_no.strip()
                    if patch.teacher is not None:
                        updated.teacher = patch.teacher.strip()
                    self.watchlist[idx] = updated
                    self.save()
                    return updated.model_copy(deep=True)
            return None

    def save_watch_item(self, updated: WatchItem) -> None:
        with self._lock:
            for idx, item in enumerate(self.watchlist):
                if item.id == updated.id:
                    self.watchlist[idx] = updated.model_copy(deep=True)
                    self.save()
                    return

    def remove_watch_item(self, item_id: str) -> bool:
        with self._lock:
            before = len(self.watchlist)
            self.watchlist = [x for x in self.watchlist if x.id != item_id]
            if len(self.watchlist) < before:
                self.save()
                return True
            return False

    def record_alert(self, event: AlertEvent) -> None:
        with self._lock:
            self.alerts.insert(0, event)
            self.alerts = self.alerts[:100]
            self.save()

    def list_alerts(self, limit: int = 50) -> list[AlertEvent]:
        with self._lock:
            return [a.model_copy(deep=True) for a in self.alerts[:limit]]

    def clear_alerts(self) -> None:
        with self._lock:
            self.alerts.clear()
            self.save()

    def add_log(self, level: str, message: str) -> LogEntry:
        with self._lock:
            entry = LogEntry(level=level, message=message)  # type: ignore[arg-type]
            self.logs.insert(0, entry)
            self.logs = self.logs[:200]
            return entry

    def list_logs(self, limit: int = 80) -> list[LogEntry]:
        with self._lock:
            return [l.model_copy(deep=True) for l in self.logs[:limit]]
