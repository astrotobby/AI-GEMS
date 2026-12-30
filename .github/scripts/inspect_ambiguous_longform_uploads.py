"""Read-only inspection of long-form uploads whose upload response was not persisted.

The tool never uploads, edits, schedules, changes visibility, or changes thumbnails.
It only reports a unique exact-title private video that matches the expected channel
and upload-time window for a ledger job whose upload had already started.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "whop-clipper"))
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from clipper import publish
from reconcile_existing_longform_upload import (
    CHANNELS,
    find_private_upload_for_job,
    parse_time,
)


def configure_token_directory() -> Path:
    """Use the same channel-token directory as production when launched from repo root."""
    publish.TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
    return publish.TOKEN_DIR

LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
JOB_ID_RE = re.compile(r"^\d{8}_(?:astrotobby|digital_nomad)_\d{4}$")


def load_target(channel_key: str) -> dict:
    expected = CHANNELS[channel_key]
    with (ROOT / "whop-clipper" / "config.toml").open("rb") as handle:
        config = tomllib.load(handle)
    target = next(
        (
            item for item in config.get("targets", [])
            if item.get("platform") == "youtube"
            and (item.get("channel") or "").strip().casefold() == expected["title"].casefold()
        ),
        None,
    )
    if not target:
        raise RuntimeError(f"Configured YouTube target not found for {expected['title']}")
    return target


def connect_read_only(channel_key: str):
    configure_token_directory()
    target = load_target(channel_key)
    creds = publish._yt_creds(target)
    if not creds:
        raise RuntimeError(f"No saved OAuth credentials for {CHANNELS[channel_key]['title']}")
    access_token = publish._yt_access_token(creds)
    client_id, client_secret, refresh_token = publish._yt_live_creds(creds)
    credentials = Credentials(
        token=access_token,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def summarize_private_video(job_id: str, channel_key: str, expected_title: str,
                            expected_channel_id: str, video_id: str, video: dict) -> dict:
    snippet = video.get("snippet") or {}
    status = video.get("status") or {}
    processing = video.get("processingDetails") or {}
    content = video.get("contentDetails") or {}
    if video.get("id") != video_id:
        raise RuntimeError("YouTube returned a different video ID than the exact-title lookup")
    if snippet.get("channelId") != expected_channel_id:
        raise RuntimeError("Exact-title candidate belongs to a different YouTube channel")
    if str(snippet.get("title") or "").strip().casefold() != expected_title.strip().casefold():
        raise RuntimeError("Exact-title candidate does not match the ledger title")
    if status.get("privacyStatus") != "private":
        raise RuntimeError(
            f"Safety stop: exact-title candidate privacy is {status.get('privacyStatus')!r}; "
            "this read-only recovery accepts private candidates only"
        )
    thumbs = snippet.get("thumbnails") or {}
    return {
        "job_id": job_id,
        "channel": CHANNELS[channel_key]["title"],
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "title": snippet.get("title"),
        "channel_id": snippet.get("channelId"),
        "privacy_status": status.get("privacyStatus"),
        "upload_status": status.get("uploadStatus"),
        "processing_status": processing.get("processingStatus"),
        "published_at": snippet.get("publishedAt"),
        "duration": content.get("duration"),
        "thumbnail_sizes_present": sorted(thumbs.keys()),
        "inspection": "read_only_private_candidate",
    }


def inspect_one(job_id: str, job: dict, yt) -> dict:
    if job.get("status") != "uploading":
        raise RuntimeError(f"Ledger status is {job.get('status')!r}, not 'uploading'")
    if job.get("video_id"):
        raise RuntimeError("Ledger already has a video ID; use the exact-ID inspection path")
    if not job.get("upload_started_at"):
        raise RuntimeError("Ledger has no upload_started_at marker; refusing candidate discovery")
    channel_key = str(job.get("channel") or "")
    if channel_key not in CHANNELS:
        raise RuntimeError(f"Unexpected ledger channel key {channel_key!r}")
    expected = CHANNELS[channel_key]
    expected_title = str(job.get("title") or "").strip()
    if not expected_title:
        raise RuntimeError("Ledger title is empty")
    target_time = parse_time(str(job.get("publish_at") or ""))
    channels = yt.channels().list(part="id,snippet", mine=True).execute().get("items") or []
    if not any(item.get("id") == expected["channel_id"] for item in channels):
        raise RuntimeError(
            f"OAuth identity does not match {expected['title']} "
            f"({expected['channel_id']}); no video lookup was attempted"
        )

    video_id = find_private_upload_for_job(
        yt,
        expected["channel_id"],
        expected_title,
        target_time,
        max_age_hours=48,
    )
    rows = yt.videos().list(
        part="id,snippet,status,processingDetails,contentDetails",
        id=video_id,
    ).execute().get("items") or []
    if len(rows) != 1:
        raise RuntimeError("YouTube did not return exactly one video for the discovered ID")
    return summarize_private_video(
        job_id, channel_key, expected_title, expected["channel_id"], video_id, rows[0]
    )


def parse_job_ids(raw: str) -> list[str]:
    values = [item.strip() for item in str(raw or "").split(",") if item.strip()]
    if not values:
        raise ValueError("At least one ledger job ID is required")
    if any(not JOB_ID_RE.fullmatch(item) for item in values):
        raise ValueError("Job IDs must use YYYYMMDD_astrotobby_HHMM or YYYYMMDD_digital_nomad_HHMM")
    if len(values) != len(set(values)):
        raise ValueError("Duplicate job IDs are not allowed")
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-ids", default=os.environ.get("JOB_IDS", ""))
    args = parser.parse_args()
    job_ids = parse_job_ids(args.job_ids)
    if not LEDGER.is_file():
        raise SystemExit("Long-form ledger was not found")
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    jobs = ledger.get("jobs") or {}

    clients = {}
    results = []
    for job_id in job_ids:
        job = jobs.get(job_id)
        if not isinstance(job, dict):
            results.append({"job_id": job_id, "result": "not_found_in_ledger"})
            continue
        channel_key = str(job.get("channel") or "")
        try:
            if channel_key not in clients:
                clients[channel_key] = connect_read_only(channel_key)
            record = inspect_one(job_id, job, clients[channel_key])
            results.append({"result": "unique_private_candidate_found", **record})
        except Exception as exc:
            results.append({
                "job_id": job_id,
                "channel": CHANNELS.get(channel_key, {}).get("title", channel_key),
                "result": "no_automatic_recovery",
                "reason": f"{type(exc).__name__}: {str(exc)[:350]}",
            })
        except SystemExit as exc:
            results.append({
                "job_id": job_id,
                "channel": CHANNELS.get(channel_key, {}).get("title", channel_key),
                "result": "no_automatic_recovery",
                "reason": str(exc)[:350],
            })

    print(json.dumps({
        "inspection": "READ_ONLY_NO_UPLOAD_NO_VIDEO_CHANGES",
        "jobs_requested": len(job_ids),
        "private_candidates_found": sum(x.get("result") == "unique_private_candidate_found" for x in results),
        "items": results,
    }, indent=2, ensure_ascii=False))
    return 0 if all(x.get("result") == "unique_private_candidate_found" for x in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
