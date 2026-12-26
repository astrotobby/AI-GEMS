#!/usr/bin/env python3
# Live release verification runs every 15 minutes; stale uploads receive read-only visibility audits.
"""Verify due long-form YouTube releases and safely repair overdue private videos.

The ledger is the source of the intended channel and release time. The YouTube
Data API is the source of actual ownership, processing and privacy state.
A video is promoted only when every safety check passes.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LEDGER_PATH = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
GRACE = timedelta(minutes=10)
MAX_LATE = timedelta(hours=24)
MAX_JOBS_PER_RUN = 20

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


def parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def same_instant(left: Any, right: Any) -> bool:
    a, b = parse_utc(left), parse_utc(right)
    if a is None or b is None:
        return False
    return abs((a - b).total_seconds()) <= 1


def verify_video_integrity(
    job: dict[str, Any],
    video: dict[str, Any],
    expected_channel_id: str,
) -> tuple[str | None, str]:
    """Fail closed unless YouTube confirms the approved metadata and completed processing."""
    snippet = video.get("snippet") or {}
    status = video.get("status") or {}
    if snippet.get("channelId") != expected_channel_id:
        return "manual_review", "YouTube video channel ID does not match the scheduled channel"

    package = job.get("package")
    if not isinstance(package, dict):
        return "manual_review", "render package metadata is missing from the ledger"
    expected_title = str(package.get("title") or "").strip()
    ledger_title = str(job.get("title") or "").strip()
    if not expected_title or not ledger_title:
        return "manual_review", "ledger or render package title is missing"
    if ledger_title != expected_title:
        return "manual_review", "ledger title and render package title do not match"
    if str(snippet.get("title") or "").strip() != expected_title[:95]:
        return "manual_review", "YouTube title does not match the approved render package"

    expected_description = package.get("description")
    if not isinstance(expected_description, str) or not expected_description.strip():
        return "manual_review", "render package description is missing"
    if str(snippet.get("description") or "") != expected_description[:4800]:
        return "manual_review", "YouTube description does not match the approved render package"

    if job.get("thumbnail_verified") is not True:
        return "manual_review", "custom thumbnail was not verified before publication"
    thumbnails = snippet.get("thumbnails") or {}
    if not isinstance(thumbnails, dict) or not any(
        isinstance(item, dict) and str(item.get("url") or "").strip()
        for item in thumbnails.values()
    ):
        return "manual_review", "YouTube did not return an attached thumbnail"

    processing = video.get("processingDetails") or {}
    processing_status = str(processing.get("processingStatus") or "").casefold()
    upload_status = str(status.get("uploadStatus") or "").casefold()
    if processing_status in {"failed", "terminated"} or upload_status in {"failed", "rejected", "deleted"}:
        return "manual_review", (
            f"YouTube processing/upload failed (processing={processing_status or 'unknown'}, "
            f"upload={upload_status or 'unknown'})"
        )
    if processing_status != "succeeded" or upload_status != "processed":
        return "wait", (
            f"YouTube processing is not complete "
            f"(processing={processing_status or 'unknown'}, upload={upload_status or 'unknown'})"
        )
    return None, ""


def decide_video_action(
    job: dict[str, Any],
    video: dict[str, Any],
    expected_channel_id: str,
    now: datetime,
) -> tuple[str, str]:
    """Return (action, reason): verify_public, promote_public, wait, or manual_review."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    expected_publish = parse_utc(job.get("publish_at"))
    if expected_publish is None:
        return "manual_review", "ledger publish_at is missing or invalid"
    current = now.astimezone(timezone.utc)
    if current < expected_publish + GRACE:
        return "wait", "release time has not passed the ten-minute grace period"
    if current - expected_publish > MAX_LATE:
        return "manual_review", "release is more than 24 hours overdue; automatic promotion is disabled"

    integrity_action, integrity_reason = verify_video_integrity(job, video, expected_channel_id)
    if integrity_action:
        return integrity_action, integrity_reason

    status = video.get("status") or {}
    privacy = str(status.get("privacyStatus") or "").casefold()
    if privacy == "public":
        return (
            "verify_public",
            "YouTube reports public; channel, title, description, thumbnail and processing verified",
        )
    if privacy != "private":
        return "manual_review", f"privacyStatus is {privacy or 'missing'}, not private"

    if not same_instant(status.get("publishAt"), job.get("publish_at")):
        return "manual_review", "YouTube publishAt does not exactly match the ledger release time"
    return "promote_public", (
        "channel, title, description, thumbnail, publishAt and completed-processing checks all passed"
    )


def has_due_jobs(ledger: dict[str, Any], now: datetime) -> bool:
    """Cheap preflight used by the 15-minute workflow before installing API dependencies."""
    current = now.astimezone(timezone.utc)
    for job in ledger.get("jobs", {}).values():
        if not isinstance(job, dict) or str(job.get("status") or "").casefold() != "scheduled":
            continue
        check = job.get("publication_check") or {}
        if check.get("state") in {
            "manual_review", "stale_public_verified", "stale_private_review", "stale_api_error"
        }:
            continue
        channel = str(job.get("channel") or "").casefold()
        target = parse_utc(job.get("publish_at"))
        if channel in CHANNELS and job.get("video_id") and target and current >= target + GRACE:
            return True
    return False


def load_ledger(path: Path = LEDGER_PATH) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError("Long-form ledger is missing; refusing publication changes")
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Long-form ledger cannot be read safely ({type(exc).__name__})") from exc
    if not isinstance(ledger, dict) or not isinstance(ledger.get("jobs"), dict):
        raise RuntimeError("Long-form ledger has an invalid structure")
    return ledger


def save_ledger(ledger: dict[str, Any], path: Path = LEDGER_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def _youtube_client(channel_key: str):
    sys.path.insert(0, str(ROOT / "whop-clipper"))
    from clipper import publish
    # publish.TOKEN_DIR is relative to the clipper working directory in existing
    # workflows. This verifier runs from repository root, so point it explicitly
    # at the same restored, encrypted-secret-derived token cache.
    publish.TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    spec = CHANNELS[channel_key]
    creds = publish._yt_creds({"channel": spec["title"]})
    if not creds:
        raise RuntimeError(f"No restored OAuth credentials for {spec['title']}")
    access = publish._yt_access_token(creds)
    client_id, client_secret, refresh_token = creds
    credentials = Credentials(
        token=access,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    channels = youtube.channels().list(part="id,snippet", mine=True).execute(num_retries=2).get("items") or []
    if not any(item.get("id") == spec["channel_id"] for item in channels):
        raise RuntimeError(f"OAuth identity does not match {spec['title']}")
    return youtube


def _list_video(youtube, video_id: str) -> dict[str, Any]:
    rows = youtube.videos().list(
        part="id,snippet,status,processingDetails",
        id=video_id,
    ).execute(num_retries=2).get("items") or []
    if not rows:
        return None
    if len(rows) != 1 or rows[0].get("id") != video_id:
        raise RuntimeError("YouTube returned an unexpected response for the exact ledger video ID")
    return rows[0]


def set_publication_check(job: dict[str, Any], state: str, checked_at: str, reason: str) -> None:
    previous = job.get("publication_check") or {}
    if previous.get("state") == state and previous.get("reason") == reason:
        return
    job["publication_check"] = {"state": state, "checked_at": checked_at, "reason": reason}


def duplicate_job_ids(
    jobs: dict[str, Any],
    current_job_id: str,
    current_job: dict[str, Any],
) -> list[str]:
    """Find another ledger row reusing this video ID or the same channel/title/release slot."""
    video_id = str(current_job.get("video_id") or "").strip()
    channel = str(current_job.get("channel") or "").casefold()
    title = str(current_job.get("title") or "").strip()
    matches: list[str] = []
    for other_id, other in jobs.items():
        if other_id == current_job_id or not isinstance(other, dict):
            continue
        other_video_id = str(other.get("video_id") or "").strip()
        same_video = bool(video_id) and other_video_id == video_id
        same_slot = (
            bool(channel)
            and str(other.get("channel") or "").casefold() == channel
            and bool(title)
            and str(other.get("title") or "").strip() == title
            and same_instant(other.get("publish_at"), current_job.get("publish_at"))
            and bool(other_video_id)
        )
        if same_video or same_slot:
            matches.append(str(other_id))
    return matches


def run_verification(
    ledger: dict[str, Any],
    youtube_clients: dict[str, Any],
    now: datetime,
    apply_publication: bool,
) -> dict[str, Any]:
    jobs = ledger["jobs"]
    due: list[tuple[str, dict[str, Any], str, bool]] = []
    stale_count = 0
    for job_id, job in jobs.items():
        if not isinstance(job, dict) or str(job.get("status") or "").casefold() != "scheduled":
            continue
        prior_check = job.get("publication_check") or {}
        if prior_check.get("state") in {
            "manual_review", "stale_public_verified", "stale_private_review", "stale_api_error"
        }:
            continue
        channel_key = str(job.get("channel") or "").casefold()
        if channel_key not in CHANNELS or not job.get("video_id"):
            continue
        target = parse_utc(job.get("publish_at"))
        if target is None or target > now.astimezone(timezone.utc) - GRACE:
            continue
        is_stale = now.astimezone(timezone.utc) - target > MAX_LATE
        if is_stale:
            set_publication_check(
                job,
                "stale_manual_review",
                now.astimezone(timezone.utc).isoformat(),
                "release is more than 24 hours overdue; read-only visibility audit only",
            )
            stale_count += 1
        due.append((job_id, job, channel_key, is_stale))

    due.sort(key=lambda item: parse_utc(item[1].get("publish_at")) or datetime.max.replace(tzinfo=timezone.utc))
    due = due[:MAX_JOBS_PER_RUN]

    counts = {
        "checked": 0, "already_public": 0, "promoted_public": 0,
        "waiting": 0, "manual_review": 0, "would_promote": 0, "errors": 0,
        "stale": stale_count, "stale_public_verified": 0, "stale_private_review": 0,
    }
    reports: list[dict[str, Any]] = []
    for job_id, job, channel_key, is_stale in due:
        spec = CHANNELS[channel_key]
        video_id = str(job["video_id"])
        checked_at = now.astimezone(timezone.utc).isoformat()
        try:
            duplicates = duplicate_job_ids(jobs, job_id, job)
            if duplicates:
                action = "manual_review"
                reason = "ledger video ID or channel/title/release slot is also assigned to job(s): " + ", ".join(duplicates[:5])
                video = None
            elif job.get("channel_id") != spec["channel_id"]:
                action, reason = "manual_review", "ledger channel_id does not match the configured channel"
                video = None
            else:
                youtube = youtube_clients[channel_key]
                video = _list_video(youtube, video_id)
                if video is None:
                    action, reason = (
                        "manual_review",
                        "YouTube Data API returned no accessible item for this ledger video ID; "
                        "the upload may have been deleted or may not belong to the authenticated channel",
                    )
                elif is_stale:
                    actual_channel = (video.get("snippet") or {}).get("channelId")
                    privacy = str((video.get("status") or {}).get("privacyStatus") or "").casefold()
                    if actual_channel != spec["channel_id"]:
                        action, reason = "manual_review", "stale video belongs to a different YouTube channel"
                    elif privacy == "public":
                        integrity_action, integrity_reason = verify_video_integrity(job, video, spec["channel_id"])
                        if integrity_action:
                            action, reason = integrity_action, integrity_reason
                        else:
                            action, reason = (
                                "stale_public_verified",
                                "older video is public; channel, metadata, thumbnail and processing verified",
                            )
                    elif privacy == "private":
                        action, reason = "stale_private_review", "older video is still private; it was not promoted"
                    else:
                        action, reason = "manual_review", f"older video privacyStatus is {privacy or 'missing'}; no change made"
                else:
                    action, reason = decide_video_action(job, video, spec["channel_id"], now)
            counts["checked"] += 1

            if action in {"verify_public", "stale_public_verified"}:
                job["status"] = "published"
                job["published_verified_at"] = checked_at
                set_publication_check(
                    job,
                    "public_verified",
                    checked_at,
                    reason,
                )
                counts["already_public"] += 1
                if action == "stale_public_verified":
                    counts["stale_public_verified"] += 1
            elif action == "stale_private_review":
                set_publication_check(job, "stale_private_review", checked_at, reason)
                counts["stale_private_review"] += 1
            elif action == "promote_public" and not apply_publication:
                set_publication_check(job, "would_promote", checked_at, reason)
                counts["would_promote"] += 1
            elif action == "promote_public":
                current_status = video.get("status") or {}
                youtube.videos().update(
                    part="status",
                    body={
                        "id": video_id,
                        "status": {
                            "privacyStatus": "public",
                            "selfDeclaredMadeForKids": bool(current_status.get("selfDeclaredMadeForKids", False)),
                        },
                    },
                ).execute(num_retries=2)
                verified = _list_video(youtube, video_id)
                verified_status = verified.get("status") or {}
                integrity_action, integrity_reason = verify_video_integrity(job, verified, spec["channel_id"])
                if integrity_action == "wait":
                    set_publication_check(job, "waiting", checked_at, integrity_reason)
                    counts["waiting"] += 1
                elif integrity_action:
                    set_publication_check(job, "manual_review", checked_at, integrity_reason)
                    counts["manual_review"] += 1
                elif str(verified_status.get("privacyStatus") or "").casefold() != "public":
                    set_publication_check(
                        job,
                        "verification_pending",
                        checked_at,
                        "privacy update was sent but YouTube has not yet confirmed public visibility",
                    )
                    counts["waiting"] += 1
                else:
                    job["status"] = "published"
                    job["published_verified_at"] = checked_at
                    set_publication_check(
                        job,
                        "public_verified",
                        checked_at,
                        "YouTube confirmed public visibility and matched channel, title, description, thumbnail and completed processing",
                    )
                    counts["promoted_public"] += 1
            elif action == "wait":
                set_publication_check(job, "waiting", checked_at, reason)
                counts["waiting"] += 1
            else:
                set_publication_check(job, "manual_review", checked_at, reason)
                counts["manual_review"] += 1
            reports.append({
                "job_id": job_id,
                "channel": spec["title"],
                "video_id": video_id,
                "action": action,
                "reason": reason,
            })
        except Exception as exc:
            detail = re.sub(r"\s+", " ", str(exc)).strip()
            for secret_name in (
                "YOUTUBE_ACCESS_TOKEN", "YOUTUBE_REFRESH_TOKEN", "YOUTUBE_CLIENT_SECRET",
                "CLIENT_SECRET", "YOUTUBE_OAUTH_ASTRO_TOBBY_JSON", "YOUTUBE_OAUTH_DIJITOL_NOMAD_JSON",
            ):
                secret_value = os.environ.get(secret_name, "")
                if secret_value:
                    detail = detail.replace(secret_value, "[REDACTED]")
            detail = re.sub(r"(?i)(Bearer\s+)[^\s]+", r"\1[REDACTED]", detail)[:260]
            reason = f"YouTube API verification failed ({type(exc).__name__}: {detail or 'no provider detail'})"
            set_publication_check(job, "api_error", checked_at, reason)
            counts["errors"] += 1
            reports.append({
                "job_id": job_id,
                "channel": spec["title"],
                "video_id": video_id,
                "action": "api_error",
                "reason": reason,
            })

    return {"counts": counts, "reports": reports}


def write_summary(result: dict[str, Any], apply_publication: bool) -> None:
    counts = result["counts"]
    lines = [
        "## YouTube publication verification",
        "",
        f"- Mode: {'automatic repair enabled' if apply_publication else 'read-only'}",
    ]
    for key in (
        "checked", "already_public", "promoted_public", "waiting", "manual_review",
        "would_promote", "stale", "stale_public_verified", "stale_private_review", "errors",
    ):
        lines.append(f"- {key.replace('_', ' ').title()}: {counts[key]}")
    lines.append("")
    for report in result["reports"]:
        lines.append(
            f"- {report['channel']} / {report['job_id']} / {report['video_id']}: "
            f"{report['action']} — {report['reason']}"
        )
    summary = "\n".join(lines) + "\n"
    print(summary)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(summary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--has-due",
        action="store_true",
        help="print true/false only; does not import Google API dependencies or mutate the ledger",
    )
    args = parser.parse_args()
    ledger = load_ledger()
    now = datetime.now(timezone.utc)
    if args.has_due:
        print("true" if has_due_jobs(ledger, now) else "false")
        return 0

    due_channels = set()
    for job in ledger["jobs"].values():
        if not isinstance(job, dict) or str(job.get("status") or "").casefold() != "scheduled":
            continue
        check = job.get("publication_check") or {}
        if check.get("state") in {
            "manual_review", "stale_public_verified", "stale_private_review", "stale_api_error"
        }:
            continue
        channel_key = str(job.get("channel") or "").casefold()
        target = parse_utc(job.get("publish_at"))
        if (
            channel_key in CHANNELS
            and job.get("video_id")
            and job.get("channel_id") == CHANNELS[channel_key]["channel_id"]
            and target is not None
            and now >= target + GRACE
        ):
            due_channels.add(channel_key)

    clients = {channel: _youtube_client(channel) for channel in sorted(due_channels)}
    apply_publication = os.environ.get("LONGFORM_LIVE_ENABLED", "").strip().lower() == "true"
    result = run_verification(ledger, clients, now, apply_publication)
    save_ledger(ledger)
    write_summary(result, apply_publication)
    return 1 if result["counts"]["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
