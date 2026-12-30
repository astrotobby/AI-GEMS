"""Read-only inspection for an existing long-form YouTube upload."""
from __future__ import annotations

import json
import sys
from pathlib import Path

# The workflow executes from whop-clipper; make that package directory importable.
sys.path.insert(0, str(Path.cwd().resolve()))

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from clipper import publish


CHANNELS = {
    "astrotobby": {
        "title": "Astro Tobby",
        "channel_id": "UCxndvpcFaVhN1bJxgWIjG_A",
    },
    "digital_nomad": {
        "title": "DIJITOL NOMAD",
        "channel_id": "UCE_cklDludc6nkU1_4K6JzA",
    },
}


def main() -> int:
    import argparse
    import tomllib

    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", required=True, choices=sorted(CHANNELS))
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args()

    ledger_path = Path("state/longform/ledger.json")
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise SystemExit("Long-form ledger is unavailable or invalid; refusing video inspection")
    jobs = ledger.get("jobs") if isinstance(ledger, dict) else None
    if not isinstance(jobs, dict):
        raise SystemExit("Long-form ledger has an invalid jobs section")
    expected_job = jobs.get(args.job_id)
    if not isinstance(expected_job, dict) or expected_job.get("video_id") != args.video_id:
        raise SystemExit("Requested video ID does not match the specified ledger job")
    duplicate_job_ids = sorted(
        job_id for job_id, job in jobs.items()
        if job_id != args.job_id and isinstance(job, dict) and job.get("video_id") == args.video_id
    )
    if duplicate_job_ids:
        raise SystemExit(
            "Duplicate video ID is recorded under other ledger job(s): "
            + ", ".join(duplicate_job_ids)
        )
    expected_title = str(expected_job.get("title") or "")

    expected = CHANNELS[args.channel]
    with Path("config.toml").open("rb") as handle:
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
        raise SystemExit("Configured YouTube target was not found")

    creds = publish._yt_creds(target)
    if not creds:
        raise SystemExit("No saved OAuth credentials for the selected channel")
    access = publish._yt_access_token(creds)
    client_id, client_secret, refresh_token = publish._yt_live_creds(creds)
    credentials = Credentials(
        token=access,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    yt = build("youtube", "v3", credentials=credentials, cache_discovery=False)

    channels = yt.channels().list(part="id,snippet", mine=True).execute().get("items") or []
    actual_channel = channels[0] if channels else {}
    if actual_channel.get("id") != expected["channel_id"]:
        raise SystemExit(
            f"OAuth channel mismatch: expected {expected['channel_id']}, "
            f"received {actual_channel.get('id')}"
        )

    rows = yt.videos().list(
        part="id,snippet,status,processingDetails",
        id=args.video_id,
    ).execute().get("items") or []
    if not rows:
        raise SystemExit("YouTube did not return the requested video")
    video = rows[0]
    snippet = video.get("snippet") or {}
    status = video.get("status") or {}
    processing = video.get("processingDetails") or {}

    description = str(snippet.get("description") or "")
    thumbnails = snippet.get("thumbnails") or {}
    thumbnail_urls = {
        name: item.get("url")
        for name, item in thumbnails.items()
        if isinstance(item, dict) and item.get("url")
    }
    title_matches_ledger = snippet.get("title") == expected_title
    processing_complete = (
        status.get("uploadStatus") == "processed"
        and processing.get("processingStatus") == "succeeded"
    )
    output = {
        "inspection": "read_only",
        "job_id": args.job_id,
        "video_id": args.video_id,
        "ledger_video_id_matches": True,
        "duplicate_job_ids": duplicate_job_ids,
        "channel_id": snippet.get("channelId"),
        "channel_matches_expected": snippet.get("channelId") == expected["channel_id"],
        "title": snippet.get("title"),
        "ledger_title": expected_title,
        "title_matches_ledger": title_matches_ledger,
        "description_present": bool(description.strip()),
        "description_length": len(description),
        "description_preview": description[:180],
        "privacy_status": status.get("privacyStatus"),
        "publish_at": status.get("publishAt"),
        "upload_status": status.get("uploadStatus"),
        "processing_status": processing.get("processingStatus"),
        "processing_complete": processing_complete,
        "thumbnail_sizes_present": sorted(thumbnails.keys()),
        "thumbnail_urls": thumbnail_urls,
    }
    print(json.dumps(output, indent=2))
    if snippet.get("channelId") != expected["channel_id"]:
        raise SystemExit("Existing video belongs to a different channel")
    if not title_matches_ledger:
        raise SystemExit("YouTube title does not match the expected long-form ledger title")
    if not description.strip():
        raise SystemExit("YouTube description is empty")
    if not thumbnail_urls:
        raise SystemExit("YouTube thumbnail URLs are missing")
    if not processing_complete:
        raise SystemExit("YouTube upload or processing is not complete")
    if status.get("privacyStatus") != "private":
        raise SystemExit("Inspection stop: the video is not private; no changes were made")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
