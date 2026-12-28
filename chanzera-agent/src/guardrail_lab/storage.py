from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALLOWED_KEYS = {
    "chat_history",
    "active_chat",
    "notebooks",
    "schedules",
    "preferences",
}


def _default_db_path() -> Path:
    custom = os.environ.get("CHANZERA_DB_PATH")
    if custom:
        return Path(custom)
    appdata = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return appdata / "Chanzera.ai" / "chanzera.db"


def _parse_ts(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Treat millisecond timestamps from JS Date.now() cleanly
        return float(value) / 1000.0 if float(value) > 1e12 else float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
        return num / 1000.0 if num > 1e12 else num
    except ValueError:
        pass
    try:
        iso = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


class ChanzeraStore:
    """Thread-safe local SQLite store for workspace state and scheduled runs."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, contextlib.closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS state_kv (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schedule_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL,
                    output TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get_all(self) -> dict[str, Any]:
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT key, value_json FROM state_kv").fetchall()
        result: dict[str, Any] = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except ValueError:
                continue
        return result

    def get_key(self, key: str, default: Any = None) -> Any:
        if key not in ALLOWED_KEYS:
            raise ValueError(f"Unsupported storage key: {key}")
        with self._lock, contextlib.closing(self._connect()) as conn:
            row = conn.execute("SELECT value_json FROM state_kv WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except ValueError:
            return default

    def set_key(self, key: str, value: Any) -> dict[str, Any]:
        if key not in ALLOWED_KEYS:
            raise ValueError(f"Unsupported storage key: {key}")
        encoded = json.dumps(value, ensure_ascii=False)
        now = time.time()
        with self._lock, contextlib.closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO state_kv (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, encoded, now),
            )
            conn.commit()
        return {"key": key, "updated_at": now}

    def list_schedule_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        capped = max(1, min(int(limit), 100))
        with self._lock, contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, schedule_id, title, prompt, status, output, created_at
                FROM schedule_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_schedule_run(
        self,
        schedule_id: str,
        title: str,
        prompt: str,
        status: str,
        output: str,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, contextlib.closing(self._connect()) as conn:
            cur = conn.execute(
                """
                INSERT INTO schedule_runs (schedule_id, title, prompt, status, output, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(schedule_id), str(title)[:200], str(prompt)[:4000], str(status)[:40], str(output)[:12000], now),
            )
            conn.commit()
            run_id = cur.lastrowid
        return {
            "id": run_id,
            "schedule_id": str(schedule_id),
            "title": str(title)[:200],
            "status": str(status)[:40],
            "output": str(output)[:12000],
            "created_at": now,
        }

    def run_due_schedules(self, router, *, now: float | None = None) -> list[dict[str, Any]]:
        """Execute any enabled schedules whose due time has passed."""
        current = time.time() if now is None else float(now)
        schedules = self.get_key("schedules", [])
        if not isinstance(schedules, list) or not schedules:
            return []
        executed: list[dict[str, Any]] = []
        changed = False
        for item in schedules:
            if not isinstance(item, dict):
                continue
            if item.get("enabled") is False:
                continue
            due_ts = _parse_ts(item.get("nextRun") or item.get("next_run") or item.get("when"))
            if due_ts is None or due_ts > current:
                continue
            prompt = str(item.get("prompt") or "").strip()
            if not prompt:
                continue
            sid = str(item.get("id") or f"sched-{int(current)}")
            title = str(item.get("title") or prompt[:50])
            route_id = str(item.get("route_id") or item.get("model") or "").strip() or None
            try:
                reply = router.chat_completion(
                    [{"role": "user", "content": prompt}],
                    route_id=route_id,
                    temperature=0.4,
                    max_tokens=384,
                )
                run_status = "ok"
            except Exception as exc:
                reply = f"Scheduled run failed: {str(exc)[:400]}"
                run_status = "error"

            rec = self.record_schedule_run(sid, title, prompt, run_status, reply)
            executed.append(rec)
            item["lastRun"] = datetime.fromtimestamp(current, tz=timezone.utc).isoformat()
            item["lastStatus"] = run_status
            item["lastOutput"] = reply[:500]
            freq = str(item.get("frequency") or item.get("repeat") or "once").lower()
            interval_min = item.get("interval_minutes")
            if isinstance(interval_min, (int, float)) and interval_min > 0:
                item["nextRun"] = datetime.fromtimestamp(current + interval_min * 60, tz=timezone.utc).isoformat()
            elif freq == "hourly":
                item["nextRun"] = datetime.fromtimestamp(current + 3600, tz=timezone.utc).isoformat()
            elif freq == "daily":
                item["nextRun"] = datetime.fromtimestamp(current + 86400, tz=timezone.utc).isoformat()
            elif freq == "weekly":
                item["nextRun"] = datetime.fromtimestamp(current + 7 * 86400, tz=timezone.utc).isoformat()
            else:
                item["enabled"] = False
            changed = True

        if changed:
            self.set_key("schedules", schedules)
        return executed

    def start_scheduler(self, router, *, interval_seconds: float = 20.0) -> None:
        with self._lock:
            if self._scheduler_thread and self._scheduler_thread.is_alive():
                return
            self._stop_event.clear()

            def _worker() -> None:
                while not self._stop_event.wait(interval_seconds):
                    try:
                        self.run_due_schedules(router)
                    except Exception:
                        pass

            self._scheduler_thread = threading.Thread(
                target=_worker,
                name="chanzera-scheduler",
                daemon=True,
            )
            self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._stop_event.set()
