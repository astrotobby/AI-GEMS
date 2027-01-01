#!/usr/bin/env python3
"""YouTube Data API quota budget for daily long-form and Shorts uploads.

Default project quota is 10,000 units/day. videos.insert costs 1,600 units,
so one shared project can fit 6 uploads (9,600 units). Shared mode is the
default and keeps publishing the highest-priority slots that still fit.
per_channel mode unlocks the full 5 long-form + 4 Shorts target.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
LONGFORM_LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
SHORTS_LEDGER = ROOT / "whop-clipper" / "state" / "shorts" / "ledger.json"
QUOTA_LEDGER = ROOT / "whop-clipper" / "state" / "youtube" / "quota-ledger.json"

DAILY_QUOTA_UNITS = 10_000
VIDEOS_INSERT_UNITS = 1_600
SHARED_UPLOAD_CAP = DAILY_QUOTA_UNITS // VIDEOS_INSERT_UNITS  # 6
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


def _google_project_number_from_oauth_json(raw: str | None) -> str:
    """Extract the Google Cloud project number from a standard OAuth client ID.

    Google OAuth client IDs use the form <project-number>-<client-id>.apps.googleusercontent.com.
    The numeric project number (not the client secret, refresh token, or full client ID) is
    the quota boundary we need to distinguish.
    """
    if not raw:
        return ""
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    client_id = str(payload.get("client_id") or "").strip()
    match = re.match(r"^(\d+)-[^\s]+\.apps\.googleusercontent\.com$", client_id)
    return match.group(1) if match else ""


def quota_mode(environ: dict[str, str] | None = None) -> str:
    """Choose per-channel quotas only when OAuth credentials prove distinct GCP projects.

    An explicit repository variable remains authoritative. When unset, compare the
    project-number prefixes of the two channel OAuth client IDs. Distinct client IDs
    in the same GCP project still share one quota pool and therefore remain in shared
    mode. Missing or unparseable identities also fail safely to shared mode.
    """
    source = os.environ if environ is None else environ
    mode = str(source.get("YOUTUBE_QUOTA_MODE") or "").strip().casefold()
    astro_project = _google_project_number_from_oauth_json(
        source.get("YOUTUBE_OAUTH_ASTRO_TOBBY_JSON")
    )
    nomad_project = _google_project_number_from_oauth_json(
        source.get("YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON")
    )
    projects_are_separate = bool(
        astro_project and nomad_project and astro_project != nomad_project
    )
    if mode == "shared":
        return "shared"
    if mode == "per_channel":
        # Never honour a per-channel override unless the OAuth clients prove
        # they belong to distinct Google Cloud projects.
        return "per_channel" if projects_are_separate else "shared"
    if mode:
        return "shared"
    return "per_channel" if projects_are_separate else "shared"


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
    rows = uploaded_slots_today(longform, shorts, now)
    if channel:
        rows = [row for row in rows if row["channel"] == channel]
    return len(rows)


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
    """Shared mode stays open; callers must still check the specific slot."""
    mode = quota_mode(environ)
    if mode == "per_channel":
        return True, "per-channel quota mode unlocks 5 long-form + 4 Shorts"
    remaining = remaining_upload_slots(None, environ)
    if remaining <= 0:
        return False, (
            f"shared quota mode has no upload budget left today "
            f"({SHARED_UPLOAD_CAP} uploads / {upload_units(SHARED_UPLOAD_CAP)} units)"
        )
    return True, (
        f"shared quota mode keeps publishing within {SHARED_UPLOAD_CAP} uploads/day; "
        f"{remaining} upload slot(s) remain"
    )


if __name__ == "__main__":
    allowed, reason = live_upload_budget_allows_dispatch()
    print(reason)
    raise SystemExit(0 if allowed else 1)
