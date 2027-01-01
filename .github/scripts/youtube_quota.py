#!/usr/bin/env python3
"""YouTube Data API upload-budget policy for daily long-form and Shorts.

YouTube's current quota model gives videos.insert a dedicated upload bucket:
100 uploads/day and 100 uploads/minute per Google Cloud project by default,
with one unit charged per insert. search.list also has its own separate
100-calls/day bucket. The general 10,000-unit/day budget applies to other
Data API methods; it must not be used to cap videos.insert calls.

This pipeline schedules nine uploads/day (five long-form plus four Shorts),
so one shared OAuth project can support the entire target comfortably.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
LONGFORM_LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
SHORTS_LEDGER = ROOT / "whop-clipper" / "state" / "shorts" / "ledger.json"
QUOTA_LEDGER = ROOT / "whop-clipper" / "state" / "youtube" / "quota-ledger.json"

# Separate daily buckets documented by the YouTube Data API quota guide.
DAILY_QUOTA_UNITS = 10_000  # General API methods; not videos.insert.
VIDEOS_INSERT_UNITS = 1  # Dedicated Video Uploads quota bucket.
VIDEO_UPLOADS_PER_PROJECT_PER_DAY = 100
VIDEO_UPLOADS_PER_PROJECT_PER_MINUTE = 100
SEARCH_LIST_CALLS_PER_PROJECT_PER_DAY = 100  # Separate bucket; not spent by videos.insert.
SHARED_UPLOAD_CAP = VIDEO_UPLOADS_PER_PROJECT_PER_DAY
QUOTA_TZ = ZoneInfo("America/Los_Angeles")  # YouTube quota resets at Pacific midnight

DEFAULT_PRIORITY = (
    "longform:astrotobby:10:00",
    "longform:digital_nomad:12:00",
    "longform:astrotobby:15:00",
    "longform:digital_nomad:18:00",
    "shorts:astrotobby:first",
    "shorts:digital_nomad:first",
    "longform:astrotobby:20:00",
    "shorts:astrotobby:second",
    "shorts:digital_nomad:second",
)
PER_CHANNEL_UPLOAD_CAP = {
    "astrotobby": 5,  # 3 long-form + 2 Shorts
    "digital_nomad": 4,  # 2 long-form + 2 Shorts
}


def upload_units(count: int) -> int:
    return int(count) * VIDEOS_INSERT_UNITS


def shared_project_daily_upload_units() -> int:
    return upload_units(9)


def per_channel_daily_upload_units() -> dict[str, int]:
    return {channel: upload_units(cap) for channel, cap in PER_CHANNEL_UPLOAD_CAP.items()}


def quota_mode(environ: dict[str, str] | None = None) -> str:
    source = os.environ if environ is None else environ
    mode = str(source.get("YOUTUBE_QUOTA_MODE") or "").strip().casefold()
    return mode or "shared"


def priority_list(environ: dict[str, str] | None = None) -> tuple[str, ...]:
    source = os.environ if environ is None else environ
    raw = str(source.get("YOUTUBE_QUOTA_PRIORITY") or "").strip()
    if not raw:
        return DEFAULT_PRIORITY
    items = tuple(part.strip() for part in raw.split(",") if part.strip())
    return items or DEFAULT_PRIORITY


def slot_key(kind: str, channel: str, slot: str) -> str:
    return f"{kind}:{channel}:{slot}"


def quota_day(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(QUOTA_TZ).date().isoformat()


def next_quota_reset(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone(QUOTA_TZ)
    tomorrow = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=QUOTA_TZ)
    return tomorrow.astimezone(timezone.utc)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def uploaded_slots_today(
    longform: dict | None = None,
    shorts: dict | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Return uploads already accepted today, counted from the durable ledgers."""
    day = quota_day(now)
    longform = longform if longform is not None else _load_json(LONGFORM_LEDGER)
    shorts = shorts if shorts is not None else _load_json(SHORTS_LEDGER)
    found: list[dict] = []

    for job_id, job in (longform.get("jobs") or {}).items():
        if not isinstance(job, dict) or str(job_id).startswith("qa_"):
            continue
        if not job.get("video_id"):
            continue
        stamped = _parse_time(
            job.get("upload_response_received_at")
            or job.get("upload_started_at")
            or job.get("scheduled_at")
            or job.get("published_verified_at")
        )
        if stamped is None or quota_day(stamped) != day:
            continue
        found.append({
            "kind": "longform",
            "channel": str(job.get("channel") or ""),
            "slot": str(job.get("slot") or ""),
            "id": str(job.get("video_id")),
            "key": slot_key("longform", str(job.get("channel") or ""), str(job.get("slot") or "")),
        })

    for key, entry in (shorts.get("slots") or {}).items():
        if not isinstance(entry, dict) or not entry.get("short_video_id"):
            continue
        stamped = _parse_time(entry.get("uploaded_at") or entry.get("verified_at"))
        if stamped is None or quota_day(stamped) != day:
            continue
        parts = str(key).split(":")
        channel = parts[0] if parts else ""
        slot = parts[-1] if parts else ""
        found.append({
            "kind": "shorts",
            "channel": channel,
            "slot": slot,
            "id": str(entry.get("short_video_id")),
            "key": slot_key("shorts", channel, slot),
        })
    return found


def uploads_today_count(
    channel: str | None = None,
    longform: dict | None = None,
    shorts: dict | None = None,
    now: datetime | None = None,
) -> int:
    """Count distinct video IDs inserted during the current Pacific quota day."""
    rows = uploaded_slots_today(longform, shorts, now)
    if channel:
        rows = [row for row in rows if row["channel"] == channel]
    # A ledger can contain more than one slot reference to an existing video.
    # One distinct YouTube video ID represents one videos.insert upload.
    return len({row["id"] for row in rows if row.get("id")})


def remaining_upload_slots(
    channel: str | None = None,
    environ: dict[str, str] | None = None,
    longform: dict | None = None,
    shorts: dict | None = None,
    now: datetime | None = None,
) -> int:
    mode = quota_mode(environ)
    if mode == "per_channel":
        if not channel:
            return sum(
                max(0, PER_CHANNEL_UPLOAD_CAP[name] - uploads_today_count(name, longform, shorts, now))
                for name in PER_CHANNEL_UPLOAD_CAP
            )
        cap = PER_CHANNEL_UPLOAD_CAP.get(channel, 0)
        return max(0, cap - uploads_today_count(channel, longform, shorts, now))
    return max(0, SHARED_UPLOAD_CAP - uploads_today_count(None, longform, shorts, now))


def planned_keys_for_today(
    environ: dict[str, str] | None = None,
    longform: dict | None = None,
    shorts: dict | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Highest-priority unfinished slots that still fit in today's remaining budget."""
    uploaded = {row["key"] for row in uploaded_slots_today(longform, shorts, now)}
    mode = quota_mode(environ)
    planned: list[str] = []
    if mode == "per_channel":
        remaining = {
            channel: remaining_upload_slots(channel, environ, longform, shorts, now)
            for channel in PER_CHANNEL_UPLOAD_CAP
        }
        for key in priority_list(environ):
            parts = key.split(":")
            channel = parts[1] if len(parts) > 1 else ""
            if key in uploaded or remaining.get(channel, 0) <= 0:
                continue
            planned.append(key)
            remaining[channel] -= 1
        return planned

    remaining = remaining_upload_slots(None, environ, longform, shorts, now)
    for key in priority_list(environ):
        if key in uploaded:
            continue
        if remaining <= 0:
            break
        planned.append(key)
        remaining -= 1
    return planned


def slot_allowed(
    kind: str,
    channel: str,
    slot: str,
    environ: dict[str, str] | None = None,
    longform: dict | None = None,
    shorts: dict | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    key = slot_key(kind, channel, slot)
    uploaded = uploaded_slots_today(longform, shorts, now)
    if any(row["key"] == key for row in uploaded):
        return True, f"{key} already uploaded today; not a new quota charge"
    if remaining_upload_slots(channel if quota_mode(environ) == "per_channel" else None, environ, longform, shorts, now) <= 0:
        return False, (
            f"{key} skipped for quota: daily upload budget is exhausted "
            f"({uploads_today_count(None, longform, shorts, now)} uploads already recorded today)"
        )
    planned = planned_keys_for_today(environ, longform, shorts, now)
    if key not in planned:
        return False, (
            f"{key} skipped for quota: higher-priority slots fill today's remaining "
            f"budget ({', '.join(planned) or 'none'})"
        )
    return True, f"{key} fits in today's remaining upload budget"


def is_quota_exceeded_error(error: BaseException | str) -> bool:
    text = str(error).casefold()
    return "quotaexceeded" in text or "quota exceeded" in text or "dailylimitexceeded" in text


def defer_until_iso(now: datetime | None = None) -> str:
    return next_quota_reset(now).isoformat()


def live_upload_budget_allows_dispatch(environ: dict[str, str] | None = None) -> tuple[bool, str]:
    """Check the dedicated videos.insert bucket; callers still check each slot."""
    mode = quota_mode(environ)
    if mode == "per_channel":
        return True, "per-channel scheduling is enabled; videos.insert has a separate 100/day project bucket"
    remaining = remaining_upload_slots(None, environ)
    if remaining <= 0:
        return False, (
            "shared YouTube project has reached the dedicated videos.insert limit "
            f"({VIDEO_UPLOADS_PER_PROJECT_PER_DAY} uploads/day)"
        )
    return True, (
        "shared YouTube project uses the dedicated videos.insert bucket "
        f"({VIDEO_UPLOADS_PER_PROJECT_PER_DAY} uploads/day, "
        f"{VIDEO_UPLOADS_PER_PROJECT_PER_MINUTE} uploads/minute); "
        f"{remaining} daily upload(s) remain"
    )


if __name__ == "__main__":
    allowed, reason = live_upload_budget_allows_dispatch()
    print(reason)
    raise SystemExit(0 if allowed else 1)
