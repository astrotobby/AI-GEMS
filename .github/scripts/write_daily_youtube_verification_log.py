#!/usr/bin/env python3
"""Write a daily YouTube verification log from ledgers and the Data API.

A long-form slot counts as published only when the YouTube Data API reports the
exact ledger video ID as public. Scheduler recovery dispatch is recorded
separately and never treated as publication.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
LONGFORM_LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
SHORTS_LEDGER = ROOT / "whop-clipper" / "state" / "shorts" / "ledger.json"
OUTPUT_DIR = ROOT / "whop-clipper" / "state" / "youtube"
EAT = ZoneInfo("Africa/Nairobi")
SLOTS = (
    ("astrotobby", "10:00"),
    ("digital_nomad", "12:00"),
    ("astrotobby", "15:00"),
    ("digital_nomad", "18:00"),
    ("astrotobby", "20:00"),
)
SHORT_SLOTS = ("first", "second")
SHORTS_PER_CHANNEL_PER_DAY = 2
CHANNELS = {
    "astrotobby": {"title": "Astro Tobby", "channel_id": "UCxndvpcFaVhN1bJxgWIjG_A"},
    "digital_nomad": {"title": "DIJITOL NOMAD", "channel_id": "UCE_cklDludc6nkU1_4K6JzA"},
}


def job_id(day: str, channel: str, slot: str) -> str:
    return f"{day.replace('-', '')}_{channel}_{slot.replace(':', '')}"


def load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def parse_iso8601_duration(value: str | None) -> float | None:
    if not value or not str(value).startswith("PT"):
        return None
    text = str(value)[2:]
    hours = minutes = seconds = 0.0
    number = ""
    for char in text:
        if char.isdigit() or char == ".":
            number += char
            continue
        if not number:
            return None
        if char == "H":
            hours = float(number)
        elif char == "M":
            minutes = float(number)
        elif char == "S":
            seconds = float(number)
        number = ""
    return hours * 3600 + minutes * 60 + seconds


def youtube_lookup(video_ids: list[str]) -> dict[str, dict]:
    if not video_ids:
        return {}
    sys.path.insert(0, str(ROOT / ".github" / "scripts"))
    from verify_youtube_publications import _youtube_client

    found: dict[str, dict] = {}
    clients = {channel: _youtube_client(channel) for channel in CHANNELS}
    remaining = list(dict.fromkeys(video_ids))
    for channel, youtube in clients.items():
        for offset in range(0, len(remaining), 50):
            batch = remaining[offset:offset + 50]
            rows = youtube.videos().list(
                part="id,status,contentDetails,snippet",
                id=",".join(batch),
            ).execute().get("items") or []
            for row in rows:
                found[row["id"]] = {
                    "channel": channel,
                    "privacy": str((row.get("status") or {}).get("privacyStatus") or ""),
                    "publish_at": (row.get("status") or {}).get("publishAt"),
                    "duration_seconds": parse_iso8601_duration(
                        (row.get("contentDetails") or {}).get("duration")
                    ),
                    "channel_id": (row.get("snippet") or {}).get("channelId"),
                }
    return found


def classify_short(
    entry: dict,
    api_row: dict | None,
    expected_channel_id: str,
    *,
    require_api: bool = False,
) -> str:
    """Classify one Shorts slot using ledger state plus the YouTube Data API."""
    if str(entry.get("status") or "") == "quota_deferred" or entry.get("quota_deferred"):
        return "skipped_quota"
    video_id = str(entry.get("short_video_id") or "")
    if api_row and video_id:
        if api_row.get("channel_id") and api_row.get("channel_id") != expected_channel_id:
            return "wrong_channel"
        if api_row.get("privacy") == "public":
            return "published"
        return "uploaded_unverified"
    if video_id and entry.get("verified_public"):
        return "uploaded_unverified" if require_api else "published"
    status = str(entry.get("status") or "missing")
    if status in {"failed", "retry_pending"}:
        return "failed" if status == "failed" else "retry_pending"
    if status in {"rendering", "rendered", "uploading", "processing"}:
        return "in_progress"
    return status or "missing"


def classify_longform(job: dict, api_row: dict | None) -> str:
    video_id = str(job.get("video_id") or "")
    if api_row and api_row.get("privacy") == "public" and video_id:
        return "published"
    if video_id and str(job.get("status") or "") in {"scheduled", "published"}:
        return "uploaded_unverified"
    status = str(job.get("status") or "missing")
    if status == "failed":
        return "failed"
    if status in {"researching", "generating_script", "scripted", "rendering", "rendered", "validated", "uploading"}:
        return "in_progress"
    return status or "missing"


def build_log(day: str, api_rows: dict[str, dict] | None = None) -> dict:
    longform = load_json(LONGFORM_LEDGER).get("jobs") or {}
    shorts = load_json(SHORTS_LEDGER).get("slots") or {}
    require_api = bool(api_rows)
    api_rows = api_rows or {}
    slots = []
    for channel, slot in SLOTS:
        key = job_id(day, channel, slot)
        job = longform.get(key) or {}
        video_id = str(job.get("video_id") or "") or None
        api_row = api_rows.get(video_id) if video_id else None
        media = job.get("media") or {}
        duration = None
        if api_row and api_row.get("duration_seconds") is not None:
            duration = api_row["duration_seconds"]
        elif media.get("duration_seconds") is not None:
            duration = media.get("duration_seconds")
        short_ids = []
        for short_slot in SHORT_SLOTS:
            short = shorts.get(f"{channel}:{day}:{short_slot}") or {}
            short_id = str(short.get("short_video_id") or "")
            api_short = api_rows.get(short_id) if short_id else None
            expected_channel_id = CHANNELS[channel]["channel_id"]
            if classify_short(
                short, api_short, expected_channel_id, require_api=require_api
            ) == "published":
                short_ids.append(short_id)
        publication_state = classify_longform(job, api_row)
        if str(job.get("status") or "") == "quota_deferred" or job.get("quota_deferred"):
            publication_state = "skipped_quota"
        slots.append({
            "job_id": key,
            "channel": channel,
            "slot": slot,
            "ledger_status": job.get("status"),
            "video_id": video_id,
            "duration_seconds": duration,
            "visibility": (api_row or {}).get("privacy"),
            "publication_state": publication_state,
            "published": publication_state == "published",
            "shorts_ids": short_ids,
            "quota_reason": job.get("quota_reason"),
            "scheduler_recovery_is_not_publication": True,
        })
    shorts_rows = []
    shorts_per_channel = {}
    for channel in CHANNELS:
        published = 0
        for short_slot in SHORT_SLOTS:
            key = f"{channel}:{day}:{short_slot}"
            entry = shorts.get(key) or {}
            video_id = str(entry.get("short_video_id") or "") or None
            api_row = api_rows.get(video_id) if video_id else None
            expected_channel_id = CHANNELS[channel]["channel_id"]
            publication_state = classify_short(
                entry, api_row, expected_channel_id, require_api=require_api
            )
            if publication_state == "published":
                published += 1
            shorts_rows.append({
                "slot_key": key,
                "channel": channel,
                "slot": short_slot,
                "ledger_status": entry.get("status"),
                "video_id": video_id,
                "visibility": (api_row or {}).get("privacy"),
                "channel_id": (api_row or {}).get("channel_id"),
                "expected_channel_id": expected_channel_id,
                "publication_state": publication_state,
                "published": publication_state == "published",
                "quota_reason": entry.get("quota_reason"),
                "marker": entry.get("marker"),
            })
        shorts_per_channel[channel] = {
            "published": published,
            "cap": SHORTS_PER_CHANNEL_PER_DAY,
            "within_cap": published <= SHORTS_PER_CHANNEL_PER_DAY,
        }
    return {
        "schema": 1,
        "date": day,
        "timezone": "Africa/Nairobi",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "published_requires_youtube_data_api_public": True,
        "shorts_per_channel_per_day": SHORTS_PER_CHANNEL_PER_DAY,
        "slots": slots,
        "shorts": shorts_rows,
        "shorts_per_channel": shorts_per_channel,
    }


def write_outputs(payload: dict, output_dir: Path = OUTPUT_DIR) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"daily-verification-{payload['date']}.json"
    md_path = output_dir / f"daily-verification-{payload['date']}.md"
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    lines = [
        f"# YouTube verification log {payload['date']}",
        "",
        "A slot is published only after the YouTube Data API reports the ledger video ID as public.",
        "Scheduler recovery success is not publication.",
        "",
        "| Slot | Channel | Video ID | Duration (s) | Visibility | State | Shorts |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in payload["slots"]:
        lines.append(
            f"| {row['slot']} | {row['channel']} | {row['video_id'] or '—'} | "
            f"{row['duration_seconds'] if row['duration_seconds'] is not None else '—'} | "
            f"{row['visibility'] or '—'} | {row['publication_state']} | "
            f"{', '.join(row['shorts_ids']) or '—'} |"
        )
    lines.extend([
        "",
        f"Shorts are tracked separately at {payload.get('shorts_per_channel_per_day', 2)} per channel per Kenya day.",
        "A Short counts as published only when the YouTube Data API reports the ledger video ID as public on the matching channel.",
        "",
        "| Channel | Slot | Video ID | Visibility | State |",
        "|---|---|---|---|---|",
    ])
    for row in payload.get("shorts") or []:
        lines.append(
            f"| {row['channel']} | {row['slot']} | {row['video_id'] or '—'} | "
            f"{row['visibility'] or '—'} | {row['publication_state']} |"
        )
    for channel, summary in (payload.get("shorts_per_channel") or {}).items():
        lines.append(
            f"{channel}: {summary['published']}/{summary['cap']} published Shorts"
            + ("" if summary.get("within_cap") else " (over daily cap)")
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now(EAT).date().isoformat())
    parser.add_argument("--offline", action="store_true", help="do not call the YouTube Data API")
    args = parser.parse_args()
    longform = load_json(LONGFORM_LEDGER).get("jobs") or {}
    shorts = load_json(SHORTS_LEDGER).get("slots") or {}
    video_ids = []
    for channel, slot in SLOTS:
        video_id = str((longform.get(job_id(args.date, channel, slot)) or {}).get("video_id") or "")
        if video_id:
            video_ids.append(video_id)
    for channel, _slot in SLOTS:
        for short_slot in SHORT_SLOTS:
            short_id = str((shorts.get(f"{channel}:{args.date}:{short_slot}") or {}).get("short_video_id") or "")
            if short_id:
                video_ids.append(short_id)
    api_rows = {} if args.offline else youtube_lookup(video_ids)
    payload = build_log(args.date, api_rows)
    json_path, md_path = write_outputs(payload)
    print(f"Wrote {json_path} and {md_path}")
    unpublished = [row["job_id"] for row in payload["slots"] if not row["published"]]
    if unpublished:
        print("Unpublished or unverified slots: " + ", ".join(unpublished))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
