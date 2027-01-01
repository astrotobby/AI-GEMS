#!/usr/bin/env python3
"""Create and publish one channel-specific Short from the latest eligible long-form video.

A slot is idempotent: its deterministic marker is checked against the channel before
upload, and the durable ledger records the source and resulting YouTube video ID.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from difflib import SequenceMatcher
from datetime import date, datetime, time as local_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "whop-clipper" / "state" / "shorts"
LEDGER = STATE / "ledger.json"
LONGFORM_LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"
TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
CHANNELS = {
    "astrotobby": {"title": "Astro Tobby", "id": "UCxndvpcFaVhN1bJxgWIjG_A", "oauth": "ASTRO_TOBBY.json"},
    "digital_nomad": {"title": "DIJITOL NOMAD", "id": "UCE_cklDludc6nkU1_4K6JzA", "oauth": "DIJITOL_NOMAD.json"},
}
CLIP_MIN_SECONDS = 25
CLIP_MAX_SECONDS = 55
CLIP_CONTEXT_WINDOW_SECONDS = 12
CLIP_SENTENCE_PAUSE_SECONDS = 0.55
SHORT_TITLE_MAX_CHARS = 69  # YouTube Shorts titles stay strictly under 70 characters.
SEMANTIC_DUPLICATE_THRESHOLD = 0.62
RECOVERY_START_DATE = date(2026, 12, 31)
RECOVERY_RETRY_COOLDOWN = timedelta(minutes=50)
TERMINAL_UPLOAD_STATES = {"failed", "rejected", "deleted"}
# First 20 hex chars of the approved F5-TTS reference WAV SHA-256.
F5_TTS_MASTER_FINGERPRINT = "sha256:f9c2d900665dcbad114b"
SHORTS_PER_CHANNEL_PER_DAY = 2
SHORTS_SCHEDULE = (
    ("astrotobby", "first", local_time(11, 30)),
    ("digital_nomad", "first", local_time(13, 30)),
    ("astrotobby", "second", local_time(16, 30)),
    ("digital_nomad", "second", local_time(19, 30)),
)
# GitHub cron is UTC. Kenya is UTC+3, so these map onto SHORTS_SCHEDULE.
SCHEDULE_UTC_FIRE = {
    "30 8 * * *": (8, 30),    # astrotobby first 11:30 EAT
    "30 9 * * *": (9, 30),    # astrotobby first retry
    "30 10 * * *": (10, 30),  # digital_nomad first 13:30 EAT
    "30 11 * * *": (11, 30),  # digital_nomad first retry
    "30 13 * * *": (13, 30),  # astrotobby second 16:30 EAT
    "30 14 * * *": (14, 30),  # astrotobby second retry
    "30 16 * * *": (16, 30),  # digital_nomad second 19:30 EAT
    "30 17 * * *": (17, 30),  # digital_nomad second retry
    "0 * * * *": None,        # hourly overdue catch-up
}


def run(args: list[str], **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def load_credentials(channel: str):
    from google.oauth2.credentials import Credentials
    sys.path.insert(0, str(ROOT / ".github" / "scripts"))
    from youtube_oauth_credentials import (
        CredentialError,
        persist_working_file,
        select_working_credentials,
    )

    try:
        selected = select_working_credentials(channel)
    except CredentialError as exc:
        raise RuntimeError(str(exc)) from exc
    persist_working_file(channel, selected)
    creds = Credentials(
        token=selected["access_token"], refresh_token=selected["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=selected["client_id"], client_secret=selected["client_secret"],
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    from googleapiclient.discovery import build
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    mine = yt.channels().list(part="id,snippet", mine=True).execute().get("items", [])
    if not any(x.get("id") == CHANNELS[channel]["id"] for x in mine):
        raise RuntimeError("OAuth identity does not own the selected channel")
    print(f"OAUTH_CHANNEL_VERIFIED {channel} {CHANNELS[channel]['id']} source={selected['source']}")
    return yt


def parse_duration(value: str) -> int:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not m:
        return 0
    h, minute, sec = (int(x or 0) for x in m.groups())
    return h * 3600 + minute * 60 + sec


UPLOAD_PLAYLIST_PAGE_SIZE = 50
UPLOAD_PLAYLIST_MAX_PAGES = 6
SHORTS_SOURCE_CANDIDATE_LIMIT = 100
# Only real long-form uploads (at least five minutes) may seed a source-derived Short.
MIN_LONGFORM_SOURCE_SECONDS = 300


def public_longform_sources(yt, channel: str) -> list[dict]:
    """Return public long-form uploads newest first, paginating beyond recent Shorts."""
    channel_id = CHANNELS[channel]["id"]
    channel_data = yt.channels().list(part="contentDetails", id=channel_id).execute().get("items", [])
    if not channel_data:
        raise RuntimeError("Configured YouTube channel was not returned")
    playlist = channel_data[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    # The uploads playlist interleaves Shorts and long forms. One page of 50
    # entries may contain only a handful of eligible long forms, hiding older
    # videos whose original MP4 is still retained. Walk a bounded number of
    # pages and batch videos.list at its 50-ID request limit.
    ids: list[str] = []
    page_token = None
    for _ in range(UPLOAD_PLAYLIST_MAX_PAGES):
        params = {
            "part": "snippet,contentDetails",
            "playlistId": playlist,
            "maxResults": UPLOAD_PLAYLIST_PAGE_SIZE,
        }
        if page_token:
            params["pageToken"] = page_token
        page = yt.playlistItems().list(**params).execute()
        ids.extend(
            video_id
            for item in page.get("items", [])
            if (video_id := item.get("contentDetails", {}).get("videoId"))
        )
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    ids = list(dict.fromkeys(ids))
    if not ids:
        raise RuntimeError("Channel uploads playlist is empty")

    rows = []
    for offset in range(0, len(ids), 50):
        batch = ids[offset:offset + 50]
        response = yt.videos().list(
            part="snippet,contentDetails,status", id=",".join(batch)
        ).execute()
        rows.extend(response.get("items", []))

    eligible = []
    for row in rows:
        snippet, status = row.get("snippet", {}), row.get("status", {})
        duration = parse_duration(row.get("contentDetails", {}).get("duration", ""))
        published = snippet.get("publishedAt", "")
        try:
            datetime.fromisoformat(published.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if (snippet.get("channelId") == channel_id and status.get("privacyStatus") == "public"
                and duration >= MIN_LONGFORM_SOURCE_SECONDS):
            eligible.append({
                "id": row["id"],
                "title": snippet.get("title", ""),
                "duration": duration,
                "published_at": published,
            })
    eligible.sort(key=lambda item: item["published_at"], reverse=True)
    return eligible


def latest_source(yt, channel: str) -> dict:
    candidates = public_longform_sources(yt, channel)
    if not candidates:
        raise RuntimeError("No public long-form source video is available on this channel")
    return candidates[0]




def owner_clone_required() -> bool:
    value = str(os.environ.get("REQUIRE_CLONED_VOICE", "")).strip().lower()
    return value in {"1", "true", "yes", "on"}


def _voice_fingerprint_ok(fingerprint: str) -> bool:
    return fingerprint.startswith("sha256:") and len(fingerprint) == len("sha256:") + 20


def job_has_owner_clone_voice(job: dict, channel: str) -> bool:
    """Return True when the ledger records approved YouTube master-voice provenance.

    New long-form renders must use the committed F5-TTS master voice. Historical
    Chatterbox owner-clone jobs remain eligible so already-published sources can
    still be clipped into Shorts.
    """
    clone = job.get("voice_clone") if isinstance(job, dict) else None
    if not isinstance(clone, dict):
        return False
    fingerprint = str(clone.get("reference_fingerprint") or "")
    if str(clone.get("channel") or "").strip().lower() != channel:
        return False
    if not _voice_fingerprint_ok(fingerprint):
        return False
    provider = str(job.get("voice_provider") or "").strip().lower()
    clone_provider = str(clone.get("provider") or "").strip().lower()
    if provider == "f5-tts" and clone_provider == "f5-tts":
        return fingerprint == F5_TTS_MASTER_FINGERPRINT
    return provider == "chatterbox" and clone_provider == "chatterbox"


def owner_clone_source_is_eligible(channel: str, source_video_id: str) -> bool:
    if not owner_clone_required():
        return True
    if not LONGFORM_LEDGER.is_file():
        return False
    data = json.loads(LONGFORM_LEDGER.read_text(encoding="utf-8"))
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        raise RuntimeError("Long-form source ledger is missing its jobs map")
    return any(
        isinstance(job, dict)
        and job.get("channel") == channel
        and job.get("video_id") == source_video_id
        and job_has_owner_clone_voice(job, channel)
        for job in jobs.values()
    )


def _valid_retained_mp4(path: Path | None) -> bool:
    return bool(path and path.is_file() and path.stat().st_size > 1_000_000)


def _restore_permanent_source_release(
    repo: str, job_id: str, channel: str, source_id: str, work: Path
) -> Path | None:
    """Download and checksum-verify the permanent long-form source release."""
    from resolve_longform_source_media import resolve_source_media

    tag = f"longform-source-{job_id}"
    view = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo],
        capture_output=True, text=True, check=False,
    )
    if view.returncode != 0:
        return None
    release_dir = work / f"permanent-{job_id}"
    release_dir.mkdir(parents=True, exist_ok=True)
    download = subprocess.run(
        ["gh", "release", "download", tag, "--repo", repo, "--dir", str(release_dir)],
        capture_output=True, text=True, check=False,
    )
    if download.returncode != 0:
        print(
            f"PERMANENT_SOURCE_MEDIA_UNAVAILABLE job={job_id} tag={tag}: "
            f"{(download.stderr or download.stdout)[-400:]}"
        )
        return None
    output = release_dir / "video_16x9.mp4"
    try:
        result = resolve_source_media(
            release_dir / "source_manifest.json", release_dir,
            job_id, channel, source_id, output,
        )
    except Exception as exc:
        print(
            f"PERMANENT_SOURCE_MEDIA_INVALID job={job_id} channel={channel} "
            f"video={source_id} error={type(exc).__name__}"
        )
        return None
    if not output.is_file():
        return None
    print(
        f"PERMANENT_SOURCE_MEDIA_RESTORED job={job_id} channel={channel} "
        f"video={source_id} bytes={result['size_bytes']}"
    )
    return output


def _restore_legacy_artifact_source(
    repo: str, job_id: str, job: dict, channel: str, source_id: str, work: Path
) -> Path | None:
    run_id = str(job.get("workflow_run_id") or "")
    artifact_name = str(job.get("artifact_name") or "")
    if not (run_id and artifact_name and run_id != "null"):
        return None
    artifact_dir = work / f"artifact-{run_id}"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    download = subprocess.run(
        ["gh", "run", "download", run_id, "--repo", repo, "--name", artifact_name, "--dir", str(artifact_dir)],
        capture_output=True, text=True, check=False,
    )
    if download.returncode != 0:
        return None
    artifact_ledger = next(artifact_dir.rglob("ledger.json"), None)
    artifact_video = next(artifact_dir.rglob("video_16x9.mp4"), None)
    if not (artifact_ledger and artifact_video):
        return None
    artifact_data = json.loads(artifact_ledger.read_text(encoding="utf-8"))
    rows = artifact_data.get("jobs") or {}
    if any(
        item.get("video_id") == source_id
        and item.get("channel") == channel
        and item.get("workflow_run_id") == run_id
        and item.get("artifact_name") == artifact_name
        for item in rows.values() if isinstance(item, dict)
    ) and _valid_retained_mp4(artifact_video):
        print(f"LEGACY_SOURCE_ARTIFACT_RESTORED job={job_id} run={run_id}")
        return artifact_video
    return None


def _restore_legacy_social_source(
    repo: str, job_id: str, channel: str, source_id: str, work: Path
) -> Path | None:
    social_tag = f"social-handoff-{job_id}"
    social_view = subprocess.run(
        ["gh", "release", "view", social_tag, "--repo", repo],
        capture_output=True, text=True, check=False,
    )
    if social_view.returncode != 0:
        return None
    social_dir = work / f"social-{job_id}"
    social_dir.mkdir(parents=True, exist_ok=True)
    download = subprocess.run(
        ["gh", "release", "download", social_tag, "--repo", repo, "--dir", str(social_dir)],
        capture_output=True, text=True, check=False,
    )
    if download.returncode != 0:
        return None
    manifest_path = social_dir / "manifest.json"
    video_path = social_dir / "video_16x9.mp4"
    if not (manifest_path.is_file() and video_path.is_file()):
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        manifest.get("job_id") == job_id
        and manifest.get("channel") == channel
        and manifest.get("video_id") == source_id
        and _valid_retained_mp4(video_path)
    ):
        print(f"LEGACY_SOCIAL_SOURCE_RESTORED job={job_id}")
        return video_path
    return None


def resolve_saved_longform_source(channel: str, source: dict, work: Path) -> Path | None:
    """Restore the original MP4 from durable release, then legacy artifact/social release."""
    if not LONGFORM_LEDGER.is_file():
        return None
    data = json.loads(LONGFORM_LEDGER.read_text(encoding="utf-8"))
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        raise RuntimeError("Long-form source ledger is missing its jobs map")
    matches = [
        (key, job) for key, job in jobs.items()
        if isinstance(job, dict)
        and job.get("channel") == channel
        and job.get("video_id") == source["id"]
    ]
    if owner_clone_required():
        matches = [(key, job) for key, job in matches if job_has_owner_clone_voice(job, channel)]
        if not matches:
            print(
                f"SHORTS_SOURCE_REJECTED_NON_CLONED_NARRATION channel={channel} "
                f"video={source.get('id')}; approved owner master-voice provenance is required"
            )
            return None
    if not matches:
        return None
    matches.sort(
        key=lambda item: str(item[1].get("published_verified_at") or item[1].get("upload_started_at") or ""),
        reverse=True,
    )
    job_id, job = matches[0]
    if owner_clone_required() and not job_has_owner_clone_voice(job, channel):
        print(
            f"SHORTS_SOURCE_REJECTED_NON_CLONED_NARRATION channel={channel} "
            f"video={source.get('id')}; approved owner master-voice provenance is required"
        )
        return None
    repo = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
    work.mkdir(parents=True, exist_ok=True)

    restored = _restore_permanent_source_release(repo, job_id, channel, source["id"], work)
    if restored:
        return restored
    restored = _restore_legacy_artifact_source(repo, job_id, job, channel, source["id"], work)
    if restored:
        return restored
    restored = _restore_legacy_social_source(repo, job_id, channel, source["id"], work)
    if restored:
        return restored
    print(
        f"NO_RETAINED_ORIGINAL_MP4 job={job_id} channel={channel} video={source.get('id')}; "
        "refusing YouTube scrape or unrelated fallback media"
    )
    return None


def latest_source_with_media(yt, channel: str, work: Path, candidate_limit: int = SHORTS_SOURCE_CANDIDATE_LIMIT) -> tuple[dict, Path]:
    """Choose the newest public long-form upload whose original MP4 can be restored."""
    candidates = public_longform_sources(yt, channel)[:max(1, candidate_limit)]
    if not candidates:
        raise RuntimeError("No public long-form source video is available on this channel")
    missing = []
    for source in candidates:
        restored = resolve_saved_longform_source(channel, source, work)
        if restored and restored.is_file() and restored.stat().st_size > 1_000_000:
            print(
                f"ARCHIVED_PUBLIC_SOURCE_SELECTED channel={channel} "
                f"video={source['id']} published={source['published_at']}"
            )
            return source, restored
        missing.append(source["id"])
    raise RuntimeError(
        f"No retained original MP4 is available for the newest {len(candidates)} public "
        f"long-form uploads on {channel}; checked video IDs: {', '.join(missing[:8])}. "
        "The Shorts worker will not scrape YouTube anonymously or clip an unrelated source."
    )


def select_source_for_slot(
    yt,
    channel: str,
    work: Path,
    source_file: str,
    source_video_id: str | None = None,
) -> tuple[dict, Path | None]:
    """Bind the chosen retained MP4 to the exact authenticated YouTube source ID.

    Scheduled/overdue runs default to the newest public source with a verified
    retained MP4. They never scrape YouTube when a release or artifact is absent.
    An explicit source_video_id is used by the workflow after it resolves the
    retained asset and prevents pairing an older MP4 with newer video metadata.
    """
    if not source_video_id and source_file == "__latest_retained__":
        # The resolver performs the single authenticated channel listing and
        # returns source metadata together with its matching retained MP4.
        return latest_source_with_media(yt, channel, work)

    candidates = public_longform_sources(yt, channel)
    if not candidates:
        raise RuntimeError("No public long-form source video is available on this channel")

    if source_video_id:
        source = next(
            (item for item in candidates if str(item.get("id")) == str(source_video_id)),
            None,
        )
        if source is None:
            raise RuntimeError(
                f"Requested source video {source_video_id} is not an eligible public "
                f"long-form upload on {channel}"
            )
        if owner_clone_required() and not owner_clone_source_is_eligible(channel, source_video_id):
            raise RuntimeError(
                f"Requested source {source_video_id} on {channel} lacks verified approved owner "
                "master-voice provenance; refusing to create a Short from it."
            )
        if source_file == "__latest_retained__":
            restored = resolve_saved_longform_source(channel, source, work)
            if not restored or not restored.is_file() or restored.stat().st_size <= 1_000_000:
                raise RuntimeError(
                    f"No retained original MP4 is available for requested source {source_video_id}; "
                    "the Shorts worker will not scrape YouTube."
                )
            return source, restored
        return source, None

    if owner_clone_required() and not owner_clone_source_is_eligible(channel, str(candidates[0].get("id") or "")):
        raise RuntimeError(
            "No eligible source video has verified approved owner master-voice narration; refusing to create a Short."
        )
    return candidates[0], None


def load_ledger():
    """Read the Shorts ledger, falling back to the last good backup.

    The ledger is the only record that stops a slot being published twice, so a
    truncated write must be recoverable instead of forcing a blind re-upload.
    """
    backup = LEDGER.with_suffix(LEDGER.suffix + ".bak")
    for path, is_backup in ((LEDGER, False), (backup, True)):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
            continue
        if is_backup:
            print(f"SHORTS_LEDGER_RECOVERED_FROM_BACKUP path={backup}", flush=True)
            save_ledger(data)
        return data
    if not LEDGER.exists() and not backup.exists():
        return {"slots": {}}
    raise RuntimeError("Shorts ledger is corrupt; refusing to upload")


def save_ledger(data):
    """Write atomically and keep the previous good copy as a backup."""
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    backup = LEDGER.with_suffix(LEDGER.suffix + ".bak")
    try:
        shutil.copyfile(LEDGER if LEDGER.exists() else tmp, backup)
    except OSError:
        pass
    tmp.replace(LEDGER)


def marker(channel: str, date: str, slot: str, source_id: str, attempt: int = 1) -> str:
    """Stable per slot and upload attempt, allowing safe retry after terminal failure."""
    digest = hashlib.sha256(
        f"{channel}|{date}|{slot}|{source_id}|{attempt}".encode()
    ).hexdigest()[:16]
    return f"AI-GEMS-SHORT:{digest}"


def list_channel_upload_ids(yt, channel: str) -> list[str]:
    """Return recent upload IDs, walking past the first playlist page."""
    uploads = yt.channels().list(
        part="contentDetails", id=CHANNELS[channel]["id"]
    ).execute()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids: list[str] = []
    page_token = None
    for _ in range(UPLOAD_PLAYLIST_MAX_PAGES):
        params = {
            "part": "contentDetails",
            "playlistId": uploads,
            "maxResults": UPLOAD_PLAYLIST_PAGE_SIZE,
        }
        if page_token:
            params["pageToken"] = page_token
        page = yt.playlistItems().list(**params).execute()
        ids.extend(
            video_id
            for item in page.get("items", [])
            if (video_id := item.get("contentDetails", {}).get("videoId"))
        )
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    return list(dict.fromkeys(ids))


def find_existing_marker(yt, channel: str, marker_value: str):
    ids = list_channel_upload_ids(yt, channel)
    for start in range(0, len(ids), 50):
        rows = yt.videos().list(
            part="snippet,status,processingDetails", id=",".join(ids[start:start + 50])
        ).execute().get("items", [])
        for row in rows:
            snippet = row.get("snippet", {})
            if marker_value in (snippet.get("tags") or []) or marker_value in (snippet.get("description") or ""):
                return row
    return None


def stored_slot_markers(entry: dict) -> list[str]:
    """Collect every idempotency marker previously written for this slot."""
    markers: list[str] = []
    current = str(entry.get("marker") or "").strip()
    if current:
        markers.append(current)
    for item in entry.get("attempt_history") or []:
        if not isinstance(item, dict):
            continue
        value = str(item.get("marker") or "").strip()
        if value and value not in markers:
            markers.append(value)
    return markers


def recover_stored_marker_upload(yt, channel: str, entry: dict, ledger, slot_key: str) -> int | None:
    """Resume a stored marker hit before any new source selection or upload."""
    stored_source = {
        "id": entry.get("source_video_id") or "",
        "title": entry.get("source_title") or "",
    }
    for marker_value in stored_slot_markers(entry):
        existing = find_existing_marker(yt, channel, marker_value)
        if not existing:
            continue
        if is_verified_public(existing):
            record_verified(ledger, slot_key, stored_source, existing, marker_value)
            print("RECOVERED_EXISTING_PUBLIC_SHORT", existing["id"])
            return 0
        if not is_terminal_failure(existing):
            entry.update({
                "short_video_id": existing["id"],
                "status": "processing",
                "marker": marker_value,
            })
            save_ledger(ledger)
            verified_row = verify_public(yt, existing["id"])
            record_verified(ledger, slot_key, stored_source, verified_row, marker_value)
            print("RECOVERED_EXISTING_PROCESSING_SHORT", existing["id"])
            return 0
        append_attempt_history(entry, "stored idempotency marker belongs to a terminally failed upload")
        entry.update({
            "attempt": max(1, int(entry.get("attempt", 1))) + 1,
            "short_video_id": None,
            "status": "retry_pending",
        })
        save_ledger(ledger)
    return None


def custom_short_occupies_slot(entry: dict | None) -> bool:
    """True only when a custom Astro Tobby Short was actually scheduled."""
    if not isinstance(entry, dict):
        return False
    video_id = str(entry.get("short_video_id") or "").strip()
    status = str(entry.get("status") or "").strip()
    marked = entry.get("custom_cloned_voice") is True or entry.get("source_kind") == "custom_cloned_voice"
    return bool(video_id) and status == "scheduled" and marked


def channel_date_short_uploads(ledger: dict, channel: str, day: str, exclude_slot: str | None = None) -> int:
    """Count Shorts already accepted for this channel and Kenya slot date."""
    count = 0
    for slot_name in ("first", "second"):
        if exclude_slot and slot_name == exclude_slot:
            continue
        entry = (ledger.get("slots") or {}).get(f"{channel}:{day}:{slot_name}") or {}
        if entry.get("short_video_id") or entry.get("verified_public") is True:
            count += 1
        elif channel == "astrotobby" and custom_short_occupies_slot(entry):
            count += 1
    return count


def scheduled_slot_date(schedule: str, now: datetime | None = None) -> str:
    """Resolve the Kenya calendar date for a GitHub schedule, even if the run starts after midnight.

    GitHub cron is UTC. A delayed 08:30 UTC Shorts slot that actually starts at
    00:30 EAT the next Kenya morning still belongs to the previous Kenya date.
    """
    tz = ZoneInfo("Africa/Nairobi")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    cron = " ".join(str(schedule or "").split())
    if cron not in SCHEDULE_UTC_FIRE:
        raise ValueError(f"Unknown Shorts schedule: {schedule}")
    fire = SCHEDULE_UTC_FIRE[cron]
    if fire is None:
        candidate = current.replace(minute=0, second=0, microsecond=0)
        if candidate > current:
            candidate -= timedelta(hours=1)
        return candidate.astimezone(tz).date().isoformat()
    hour, minute = fire
    candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > current:
        candidate -= timedelta(days=1)
    return candidate.astimezone(tz).date().isoformat()


def transcribe(video: Path):
    from faster_whisper import WhisperModel
    model = WhisperModel(os.environ.get("SHORTS_WHISPER_MODEL", "base"), device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(video), vad_filter=True, word_timestamps=True, beam_size=1)
    words = []
    for segment in segments:
        for word in (segment.words or []):
            token = word.word.strip()
            if token:
                words.append({"start": float(word.start), "end": float(word.end), "text": token})
    if len(words) < 40:
        raise RuntimeError("Source transcript is too short to produce two meaningful Shorts")
    return words



def _clip_tokens(text: str) -> list[str]:
    """Normalize transcript text for deterministic topic and similarity analysis."""
    return [token.casefold() for token in re.findall(r"[\w']+", str(text or ""), flags=re.UNICODE)]


_CLIP_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "for", "from",
    "had", "has", "have", "he", "her", "his", "i", "if", "in", "into", "is", "it",
    "its", "me", "my", "of", "on", "or", "our", "she", "so", "that", "the", "their",
    "them", "there", "they", "this", "those", "to", "was", "we", "were", "what",
    "when", "where", "which", "who", "why", "will", "with", "you", "your",
}
_CLIP_HOOK_PHRASES = (
    "the reason", "here is why", "here's why", "what happened", "what if",
    "the problem", "the mistake", "the first", "the biggest", "turns out",
    "nobody expected", "most people", "the truth is", "this is why",
)
_CLIP_DEVELOPMENT_PHRASES = (
    "because", "for example", "for instance", "which means", "the reason",
    "however", "but", "instead", "first", "then", "after that", "before",
    "as a result", "leads to", "causes", "the problem", "on the other hand",
)
_CLIP_PAYOFF_PHRASES = (
    "that's why", "that is why", "which is why", "which means", "that means",
    "as a result", "the result", "in the end", "ultimately", "so now",
    "this is why", "what this means",
)
_CLIP_DANGLING_OPENERS = {
    "he", "she", "they", "it", "this", "that", "these", "those", "there",
    "him", "her", "them", "his", "their", "its",
}
_CLIP_DANGLING_ENDINGS = {
    "and", "or", "but", "because", "which", "who", "that", "although",
    "however", "so", "if", "when", "while", "to", "with",
}
_CLIP_CONJUNCTION_STARTS = {
    "and", "or", "but", "nor", "yet", "so", "because", "although", "though",
    "unless", "until", "while", "if",
}
_CLIP_PREPOSITION_STARTS = {
    "of", "in", "on", "at", "to", "for", "from", "with", "by", "about",
    "into", "onto", "upon", "over", "under", "after", "before", "between",
    "among", "through", "during", "without", "within", "against", "toward",
    "towards", "across", "around", "behind", "beyond", "despite", "except",
    "inside", "outside", "near", "off", "out", "past", "via", "along",
    "as", "than", "since",
}
_CLIP_QUESTION_STARTS = {
    "why", "how", "what", "when", "where", "who", "whom", "whose", "which",
    "can", "could", "does", "did", "do", "is", "are", "was", "were",
    "will", "would", "should", "may", "might",
}
_CLIP_ARTICLE_DETERMINERS = {"a", "an", "the", "this", "that"}


def build_context_map(words, duration: float | None = None,
                      window_seconds: float = CLIP_CONTEXT_WINDOW_SECONDS) -> list[dict]:
    """Create a compact, chronological context map before candidate selection."""
    if window_seconds <= 0:
        raise ValueError("Context window must be positive")
    buckets: dict[int, list[dict]] = {}
    for word in words or []:
        start = float(word.get("start", 0))
        if start < 0:
            continue
        bucket_id = int(start // window_seconds)
        buckets.setdefault(bucket_id, []).append(word)
    context = []
    for bucket_id in sorted(buckets):
        bucket = buckets[bucket_id]
        text = " ".join(str(item.get("text") or "").strip() for item in bucket).strip()
        tokens = [x for x in _clip_tokens(text) if x not in _CLIP_STOPWORDS and len(x) > 2]
        terms = [term for term, _ in Counter(tokens).most_common(6)]
        start = float(bucket[0].get("start", bucket_id * window_seconds))
        end = float(bucket[-1].get("end", start))
        if duration is not None:
            end = min(end, float(duration))
        if not text or end <= start:
            continue
        context.append({
            "id": f"context-{bucket_id:04d}",
            "start": round(start, 3),
            "end": round(end, 3),
            "summary": text[:420],
            "topic_terms": terms,
            "word_count": len(bucket),
        })
    return context


def _phrase_hits(text: str, phrases: tuple[str, ...]) -> list[str]:
    lowered = str(text or "").casefold()
    return [phrase for phrase in phrases if phrase in lowered]


def _sentence_count(text: str) -> int:
    return max(1, len(re.findall(r"[.!?](?=\s|$)", str(text or ""))))


def analyze_clip_candidate(words, start: float, end: float,
                           context_map: list[dict] | None = None) -> dict:
    """Score a source window for a stand-alone hook, development and earned payoff."""
    selected = [
        item for item in words
        if float(item.get("start", -1)) >= start and float(item.get("end", 0)) <= end
    ]
    text = " ".join(str(item.get("text") or "").strip() for item in selected).strip()
    tokens = _clip_tokens(text)
    lowered = text.casefold()
    head = " ".join(tokens[:10])
    tail = " ".join(tokens[-24:])
    first = tokens[0] if tokens else ""
    last = tokens[-1] if tokens else ""
    hook_hits = _phrase_hits(head, _CLIP_HOOK_PHRASES)
    development_hits = _phrase_hits(lowered, _CLIP_DEVELOPMENT_PHRASES)
    payoff_hits = _phrase_hits(tail, _CLIP_PAYOFF_PHRASES)
    sentences = _sentence_count(text)
    question_open = bool(re.match(r"^(why|how|what|when|where|who|can|could|does|did|is|are)\b", lowered))
    numeric_hook = bool(first.isdigit() or first in {
        "one", "two", "three", "four", "five", "first", "second", "half", "million", "billion"
    })
    hook_points = min(3, len(hook_hits) + int(question_open or numeric_hook))
    development_points = min(3, len(development_hits))
    payoff_points = min(3, len(payoff_hits) + int(sentences >= 3 and last not in _CLIP_DANGLING_ENDINGS))
    opening_penalty = 2 if first in _CLIP_DANGLING_OPENERS else 0
    ending_penalty = 2 if last in _CLIP_DANGLING_ENDINGS else 0
    seconds = max(1.0, float(end) - float(start))
    words_per_second = len(selected) / seconds
    density_points = 1.0 if 1.7 <= words_per_second <= 3.8 else max(
        0.0, 1.0 - abs(words_per_second - 2.7) * 0.28
    )
    sentence_points = min(2, max(0, sentences - 1))
    score = (
        hook_points * 2.0 + development_points * 1.5 + payoff_points * 2.0
        + sentence_points + density_points - opening_penalty - ending_penalty
    )
    relevant_context = [
        item for item in (context_map or [])
        if float(item.get("end", 0)) > start and float(item.get("start", 0)) < end
    ]
    topic_terms = []
    for unit in relevant_context:
        for term in unit.get("topic_terms", []):
            if term not in topic_terms:
                topic_terms.append(term)
    sentences_text = [
        part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()
    ]
    hook_text = sentences_text[0] if sentences_text else text[:180]
    payoff_text = sentences_text[-1] if sentences_text else text[-180:]
    development_text = " ".join(sentences_text[1:-1]) if len(sentences_text) > 2 else (
        sentences_text[1] if len(sentences_text) == 2 else ""
    )
    return {
        "score": round(score, 3),
        "standalone": opening_penalty == 0 and ending_penalty == 0,
        "hook": hook_text[:320],
        "development": development_text[:520],
        "payoff": payoff_text[:320],
        "hook_signals": hook_hits,
        "development_signals": development_hits,
        "payoff_signals": payoff_hits,
        "word_count": len(selected),
        "words_per_second": round(words_per_second, 3),
        "sentence_count": sentences,
        "context_unit_ids": [unit["id"] for unit in relevant_context],
        "topic_terms": topic_terms[:12],
        "penalties": {
            "context_dependent_opening": opening_penalty,
            "trailing_fragment": ending_penalty,
        },
    }


def _semantic_clip_similarity(left: str, right: str) -> float:
    """Compare two moments by phrase overlap as well as exact sequence similarity."""
    left_tokens = [x for x in _clip_tokens(left) if x not in _CLIP_STOPWORDS]
    right_tokens = [x for x in _clip_tokens(right) if x not in _CLIP_STOPWORDS]
    if not left_tokens or not right_tokens:
        return 0.0
    left_set, right_set = set(left_tokens), set(right_tokens)
    union = left_set | right_set
    jaccard = len(left_set & right_set) / max(1, len(union))
    containment = len(left_set & right_set) / max(1, min(len(left_set), len(right_set)))
    sequence = SequenceMatcher(
        None, " ".join(left_tokens), " ".join(right_tokens), autojunk=False
    ).ratio()
    return round(max(jaccard, containment * 0.78, sequence * 0.92), 4)


def _word_text(word) -> str:
    return str((word or {}).get("text") or "").strip()


def _token_core(token: str) -> str:
    tokens = _clip_tokens(token)
    return tokens[0] if tokens else ""


def _strip_token_wrappers(token: str) -> str:
    return str(token or "").strip().rstrip("\"')]}>")


def _ends_sentence(token: str) -> bool:
    cleaned = _strip_token_wrappers(token)
    return bool(cleaned) and cleaned[-1] in ".!?"


def _ends_clause_pause(token: str) -> bool:
    cleaned = _strip_token_wrappers(token)
    return bool(cleaned) and cleaned[-1] in ",;:"


def _starts_with_lowercase(token: str) -> bool:
    for char in str(token or ""):
        if char.isalpha():
            return char.islower()
    return False


def _transcript_has_mixed_case(words) -> bool:
    saw_lower = False
    saw_upper = False
    for word in words or []:
        for char in _word_text(word):
            if char.islower():
                saw_lower = True
            elif char.isupper():
                saw_upper = True
            if saw_lower and saw_upper:
                return True
    return False


def is_clean_clip_opening(token: str, *, mixed_case: bool) -> bool:
    """Return True when a clip may open on this word without starting mid-clause."""
    core = _token_core(token)
    if not core:
        return False
    if core in _CLIP_QUESTION_STARTS:
        return not (mixed_case and _starts_with_lowercase(token))
    if core in _CLIP_CONJUNCTION_STARTS or core in _CLIP_PREPOSITION_STARTS:
        return False
    if mixed_case and _starts_with_lowercase(token):
        return False
    return True


def _is_bare_number_or_age_fragment(token: str) -> bool:
    """True for openings like '35', '-year', '-old', or '35-year-old'."""
    raw = str(token or "").strip().lstrip("\"'([{")
    if not raw:
        return False
    core = _token_core(raw)
    if core.isdigit():
        return True
    lowered = raw.casefold().strip(".,!?;:\"')]}>")
    if re.fullmatch(r"-?(?:year|years|yr|yrs|old)", lowered):
        return True
    if re.match(r"^\d+\s*-?\s*(?:year|yr)", lowered):
        return True
    return False


def _spoken_word_indexes(words) -> list[int]:
    return [index for index, word in enumerate(words or []) if _word_text(word)]


def _previous_spoken_text(words, index: int) -> str:
    for previous in range(index - 1, -1, -1):
        text = _word_text(words[previous])
        if text:
            return text
    return ""


def is_genuine_sentence_start(words, index: int) -> bool:
    """Clip starts must be the first spoken word or immediately after . ? !"""
    spoken = _spoken_word_indexes(words)
    if index not in spoken:
        return False
    if index == spoken[0]:
        return True
    return _ends_sentence(_previous_spoken_text(words, index))


def is_valid_clip_start(words, index: int, *, mixed_case: bool) -> bool:
    """Reject mid-sentence, lowercase, and article-stripped age/number fragments."""
    if not is_genuine_sentence_start(words, index):
        return False
    token = _word_text(words[index])
    if not is_clean_clip_opening(token, mixed_case=mixed_case):
        return False
    previous = _previous_spoken_text(words, index)
    if previous and _token_core(previous) in _CLIP_ARTICLE_DETERMINERS:
        if _is_bare_number_or_age_fragment(token):
            return False
    return True


def _index_for_word(words, target) -> int | None:
    target_start = float((target or {}).get("start", -1))
    target_text = _word_text(target)
    for index, word in enumerate(words or []):
        if _word_text(word) == target_text and abs(float(word.get("start", -2)) - target_start) < 1e-6:
            return index
    return None


def iter_transcript_sentences(words) -> list[list[dict]]:
    """Group word timestamps into sentences using punctuation, pauses, and casing."""
    units: list[list[dict]] = []
    current: list[dict] = []
    mixed_case = _transcript_has_mixed_case(words)
    previous_end = None
    previous_text = ""
    for word in words or []:
        text = _word_text(word)
        if not text:
            continue
        start = float(word.get("start", 0.0))
        gap = (start - previous_end) if previous_end is not None else 0.0
        starts_new = False
        if current:
            if _ends_sentence(previous_text):
                starts_new = True
            elif gap >= CLIP_SENTENCE_PAUSE_SECONDS and not _ends_clause_pause(previous_text):
                starts_new = True
            elif (
                mixed_case
                and not _starts_with_lowercase(text)
                and _starts_with_lowercase(previous_text)
                and not _ends_clause_pause(previous_text)
            ):
                starts_new = True
        if starts_new and current:
            units.append(current)
            current = []
        current.append(word)
        previous_end = float(word.get("end", start))
        previous_text = text
    if current:
        units.append(current)
    return units


def _sentence_is_complete(unit: list[dict], next_unit: list[dict] | None, mixed_case: bool) -> bool:
    if not unit:
        return False
    last = _word_text(unit[-1])
    last_core = _token_core(last)
    if last_core in _CLIP_DANGLING_ENDINGS:
        return False
    if _ends_sentence(last):
        return True
    if next_unit is None:
        return not (mixed_case and _starts_with_lowercase(last))
    next_text = _word_text(next_unit[0])
    return is_clean_clip_opening(next_text, mixed_case=mixed_case) or _ends_sentence(last)


def complete_sentence_spans(words) -> list[tuple[float, float]]:
    """Return every complete-sentence clip window that already fits duration bounds."""
    sentences = iter_transcript_sentences(words)
    mixed_case = _transcript_has_mixed_case(words)
    spans: list[tuple[float, float]] = []
    for index, first in enumerate(sentences):
        if not first:
            continue
        start_index = _index_for_word(words, first[0])
        if start_index is None or not is_valid_clip_start(words, start_index, mixed_case=mixed_case):
            continue
        start = float(first[0].get("start", 0.0))
        for end_index in range(index, len(sentences)):
            last = sentences[end_index]
            if not last:
                continue
            end = float(last[-1].get("end", start))
            length = end - start
            if length > CLIP_MAX_SECONDS:
                break
            if length < CLIP_MIN_SECONDS:
                continue
            next_unit = sentences[end_index + 1] if end_index + 1 < len(sentences) else None
            if not _sentence_is_complete(last, next_unit, mixed_case):
                continue
            spans.append((round(start, 3), round(end, 3)))
    return spans


def align_clip_sentence_boundaries(words, start: float, end: float) -> tuple[float, float] | None:
    """Snap a candidate window onto a clean complete-sentence span.

    Mid-sentence, conjunction, and preposition openings are rejected. When the
    nearby nudge cannot satisfy duration bounds, the next clean complete-sentence
    candidate is used. Raw mid-sentence timestamps are never returned.
    """
    spans = complete_sentence_spans(words)
    if not spans:
        return None
    start = float(start)
    end = float(end)

    def rank(span: tuple[float, float]) -> tuple[float, float, float]:
        span_start, span_end = span
        start_cost = abs(span_start - start)
        end_cost = abs(span_end - end)
        late_penalty = 8.0 if span_start >= end else 0.0
        return (start_cost + end_cost + late_penalty, start_cost, span_start)

    best_start, best_end = min(spans, key=rank)
    return best_start, best_end


def _strip_hashtags(text: str) -> str:
    cleaned = re.sub(r"#\S*", " ", str(text or ""))
    cleaned = cleaned.replace("#", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_title_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _strip_hashtags(text).casefold()).strip()


def opening_hook_text(clip_text: str, analysis: dict | None = None) -> str:
    hook = _strip_hashtags(str((analysis or {}).get("hook") or ""))
    if hook:
        return hook
    text = _strip_hashtags(clip_text)
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    return parts[0] if parts else text


def _trim_title(text: str, limit: int = SHORT_TITLE_MAX_CHARS) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip(" -–—|,;:")
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" -–—|,;:.")


def _titles_collide(left: str, right: str) -> bool:
    first, second = _normalize_title_key(left), _normalize_title_key(right)
    if not first or not second:
        return False
    return first == second or first in second or second in first


def _curiosity_title_from_hook(hook: str) -> str:
    cleaned = _strip_hashtags(hook).strip(" \"'")
    if not cleaned:
        return "What happens next in this story?"
    statement = cleaned[:-1].strip() if cleaned.endswith((".", "!")) else cleaned
    if statement.endswith("?"):
        return statement
    if statement.lower().startswith(("why ", "how ", "what ", "when ", "who ", "where ")):
        return statement if statement.endswith("?") else f"{statement}?"
    if 12 <= len(statement) <= SHORT_TITLE_MAX_CHARS:
        return statement
    clause = re.split(r"[,:;]| because | which | that ", statement, maxsplit=1)[0].strip()
    if 12 <= len(clause) <= SHORT_TITLE_MAX_CHARS:
        return clause
    lowered = statement[0].lower() + statement[1:] if statement else statement
    return f"Why {lowered}?"


def build_short_title(hook: str, source_title: str = "") -> str:
    """Build a punchy Short-native title from the clip opening hook."""
    candidate = _trim_title(_curiosity_title_from_hook(hook))
    source_title = _strip_hashtags(source_title)
    if (not candidate) or _titles_collide(candidate, source_title):
        hook_text = _strip_hashtags(hook).rstrip(".!?")
        rewritten = _trim_title(
            f"What this moment reveals: {hook_text or 'the hidden detail'}"
        )
        if (not rewritten) or _titles_collide(rewritten, source_title):
            rewritten = _trim_title("The detail most people miss in this story")
        candidate = rewritten
    candidate = candidate.replace("#", "").strip()
    if len(candidate) >= 70:
        candidate = _trim_title(candidate, SHORT_TITLE_MAX_CHARS)
    return candidate


def validated_short_title(clip_text: str, source: dict | None = None, analysis: dict | None = None) -> str:
    """Return the final Short title after hook, length, and hashtag checks."""
    source = source or {}
    hook = opening_hook_text(clip_text, analysis)
    title = build_short_title(hook, source.get("title") or "")
    if "#" in title or len(title) >= 70:
        raise RuntimeError("Short title must be hashtag-free and under 70 characters")
    if not title:
        raise RuntimeError("Short title must be a non-empty hook-based title")
    return title


def select_clip_with_analysis(words, duration: int, used_ranges=None, used_texts=None):
    """Select the strongest context-complete, semantically unique source interval."""
    used_ranges = used_ranges or []
    used_texts = [str(item or "") for item in (used_texts or []) if str(item or "").strip()]
    context_map = build_context_map(words, duration)
    mixed_case = _transcript_has_mixed_case(words)
    candidates = []
    for aligned_start, aligned_end in complete_sentence_spans(words):
        if aligned_end > float(duration) + 0.05:
            continue
        selected = [
            word for word in words
            if word["start"] >= aligned_start and word["end"] <= aligned_end
        ]
        if len(selected) < 35:
            continue
        start_index = _index_for_word(words, selected[0])
        if start_index is None or not is_valid_clip_start(words, start_index, mixed_case=mixed_case):
            continue
        text = " ".join(word["text"] for word in selected).strip()
        if any(
            not (aligned_end <= old_start or aligned_start >= old_end)
            for old_start, old_end in used_ranges
        ):
            continue
        near_duplicate = max(
            (_semantic_clip_similarity(text, previous) for previous in used_texts),
            default=0.0,
        )
        if near_duplicate >= SEMANTIC_DUPLICATE_THRESHOLD:
            continue
        analysis = analyze_clip_candidate(words, aligned_start, aligned_end, context_map)
        analysis["semantic_similarity_to_previous"] = near_duplicate
        candidates.append((analysis["score"], aligned_start, aligned_end, selected, text, analysis))
    if not candidates:
        raise RuntimeError(
            "No context-complete, non-overlapping and semantically distinct moment remains in the latest source video"
        )
    candidates.sort(key=lambda item: (-item[0], item[1]))
    _, start, end, selected, text, analysis = candidates[0]
    return text, start, end, selected, analysis


def select_clip(words, duration: int, used_ranges=None, used_texts=None):
    """Compatibility wrapper retaining the original four-item return contract."""
    text, start, end, selected, _ = select_clip_with_analysis(
        words, duration, used_ranges=used_ranges, used_texts=used_texts
    )
    return text, start, end, selected


def build_short_edit_plan(channel: str, slot: str, target_date: str, source: dict,
                          start: float, end: float, words, analysis: dict) -> dict:
    selected = [
        item for item in words
        if float(item.get("start", -1)) >= start and float(item.get("end", 0)) <= end
    ]
    return {
        "schema_version": 1,
        "editorial_system": "edit-labs-ai-adapted",
        "channel": channel,
        "slot": slot,
        "target_date": target_date,
        "source_video_id": source.get("id"),
        "source_title": source.get("title"),
        "source_interval": {"start": round(float(start), 3), "end": round(float(end), 3)},
        "transcript": " ".join(str(item.get("text") or "").strip() for item in selected).strip(),
        "word_timing": [
            {"start": round(float(item["start"]) - start, 3),
             "end": round(float(item["end"]) - start, 3),
             "text": str(item.get("text") or "").strip()}
            for item in selected
        ],
        "story_beats": {
            "hook": analysis.get("hook", ""),
            "development": analysis.get("development", ""),
            "payoff": analysis.get("payoff", ""),
        },
        "quality": analysis,
        "visual_policy": "original-source-footage-only",
        "caption_policy": "word-level-source-timing",
        "branding": "none",
    }


def write_srt(words, start, end, path: Path):
    selected = [w for w in words if w["start"] >= start and w["end"] <= end]
    def stamp(t):
        ms = int(max(0, t) * 1000)
        h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"
    lines = []
    # Word-by-word captions, timed from Whisper word alignment.
    for i in range(0, len(selected), 1):
        group = selected[i:i+1]
        if not group:
            continue
        lines.extend([str(i + 1), f"{stamp(group[0]['start']-start)} --> {stamp(group[-1]['end']-start)}",
                      " ".join(x["text"] for x in group), ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def render_clip(source: Path, words, start: int, end: int, out: Path, work: Path):
    srt = work / (out.stem + ".srt")
    write_srt(words, start, end, srt)
    subtitle_path = str(srt.resolve()).replace("\\", "/").replace(":", "\\:")
    vf = f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,subtitles='{subtitle_path}':force_style='FontName=Arial,FontSize=48,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=4,Shadow=1,Alignment=2,MarginV=300'"
    run(["ffmpeg", "-y", "-ss", str(start), "-i", str(source), "-t", str(end-start),
         "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if not out.exists() or out.stat().st_size < 100_000:
        raise RuntimeError("FFmpeg did not produce a valid vertical Short")


def upload(yt, channel, clip: Path, source, slot_key, marker_value, clip_number,
           clip_text: str = "", analysis: dict | None = None):
    from googleapiclient.http import MediaFileUpload
    title = validated_short_title(clip_text, source, analysis)
    # The idempotency marker goes in the description as well as the tags. Tags are
    # normalised (and sometimes dropped) by YouTube, and find_existing_marker()
    # already accepts a description hit, so relying on tags alone could let a
    # recovery run upload the same Short twice. The marker is emitted first so it
    # survives the length cap below.
    source_title = _strip_hashtags(source.get("title") or "")
    description = (
        f"{marker_value}\n\n"
        f"A key moment from: {source_title}\n"
        f"Watch the full video: https://youtu.be/{source['id']}"
    )
    if "#" in description:
        raise RuntimeError("Short description must stay hashtag-free")
    body = {"snippet": {"title": title[:100], "description": description[:4900],
                        "tags": ["Shorts", "AI", "technology", marker_value], "categoryId": "28"},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(clip), chunksize=8*1024*1024, resumable=True))
    response = None
    while response is None:
        _, response = req.next_chunk()
    video_id = response["id"]
    return video_id


def verify_public(yt, video_id):
    deadline = time.time() + 600
    last = None
    while time.time() < deadline:
        rows = yt.videos().list(part="snippet,status,processingDetails", id=video_id).execute().get("items", [])
        if rows:
            row = rows[0]
            last = row
            if row.get("status", {}).get("privacyStatus") == "public" and row.get("processingDetails", {}).get("processingStatus") == "succeeded":
                return row
            if row.get("status", {}).get("uploadStatus") in {"failed", "rejected", "deleted"}:
                raise RuntimeError("YouTube rejected or failed processing the uploaded Short")
        time.sleep(20)
    raise RuntimeError(f"Short upload is not yet verified public and processed: {video_id}; last={last}")


def video_status(yt, video_id: str):
    rows = yt.videos().list(
        part="snippet,status,processingDetails", id=video_id
    ).execute().get("items", [])
    return rows[0] if rows else None


def is_verified_public(row) -> bool:
    return bool(
        row
        and row.get("status", {}).get("privacyStatus") == "public"
        and row.get("processingDetails", {}).get("processingStatus") == "succeeded"
    )


def is_terminal_failure(row) -> bool:
    if not row:
        return True
    upload_status = row.get("status", {}).get("uploadStatus")
    processing_status = row.get("processingDetails", {}).get("processingStatus")
    return upload_status in TERMINAL_UPLOAD_STATES or processing_status == "failed"


def record_verified(ledger, slot_key: str, source: dict, row, marker_value: str):
    entry = ledger["slots"].setdefault(slot_key, {})
    entry.update({
        "source_video_id": entry.get("source_video_id") or source["id"],
        "source_title": entry.get("source_title") or source.get("title"),
        "short_video_id": row["id"],
        "verified_public": True,
        "status": "verified_public",
        "marker": marker_value,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "youtube_url": f"https://youtu.be/{row['id']}",
    })
    save_ledger(ledger)


def append_attempt_history(entry, reason: str):
    history = entry.setdefault("attempt_history", [])
    history.append({
        "attempt": entry.get("attempt", 1),
        "short_video_id": entry.get("short_video_id"),
        "marker": entry.get("marker"),
        "status": entry.get("status"),
        "reason": reason,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    })


def mark_attempt_failed(ledger, slot_key: str, exc: Exception):
    """Keep failed work explicitly outstanding for the persistent recovery worker."""
    entry = ledger["slots"].setdefault(slot_key, {"attempt": 1, "attempt_history": []})
    entry.update({
        "status": "retry_pending",
        "verified_public": False,
        "last_failure_type": type(exc).__name__,
        "last_failure_at": datetime.now(timezone.utc).isoformat(),
    })
    return entry


def execute_slot(args) -> int:
    """Persist a bounded failure state before propagating a slot exception."""
    try:
        return publish_slot(args)
    except Exception as exc:
        key = f"{args.channel}:{args.date}:{args.slot}"
        ledger = load_ledger()
        mark_attempt_failed(ledger, key, exc)
        save_ledger(ledger)
        raise


def publish_slot(args) -> int:
    slot_key = f"{args.channel}:{args.date}:{args.slot}"
    ledger = load_ledger()
    existing = (ledger.get("slots") or {}).get(slot_key) or {}
    if args.channel == "astrotobby" and custom_short_occupies_slot(existing):
        print(
            "SLOT_SKIPPED_CUSTOM_SCHEDULED "
            f"channel=astrotobby date={args.date} slot={args.slot} "
            f"short={existing.get('short_video_id')}"
        )
        return 0
    entry = ledger["slots"].setdefault(slot_key, {"attempt": 1, "attempt_history": []})
    entry["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
    entry["recovery_attempts"] = int(entry.get("recovery_attempts", 0)) + (1 if args.recovery else 0)
    save_ledger(ledger)

    yt = load_credentials(args.channel)
    attempt = max(1, int(entry.get("attempt", 1)))

    # Resume or verify a known upload before relying on the current source video.
    existing_id = str(entry.get("short_video_id") or "")
    if existing_id:
        row = video_status(yt, existing_id)
        stored_source = {
            "id": entry.get("source_video_id") or "",
            "title": entry.get("source_title") or "",
        }
        if is_verified_public(row):
            record_verified(ledger, slot_key, stored_source, row, entry.get("marker") or "")
            print("SLOT_ALREADY_VERIFIED", existing_id)
            return 0
        if row and not is_terminal_failure(row):
            entry["status"] = "processing"
            save_ledger(ledger)
            verified_row = verify_public(yt, existing_id)
            record_verified(ledger, slot_key, stored_source, verified_row, entry.get("marker") or "")
            print("RECOVERED_PROCESSING_UPLOAD", existing_id)
            return 0
        append_attempt_history(entry, "previous upload is missing or terminally failed")
        attempt += 1
        entry.update({
            "attempt": attempt,
            "short_video_id": None,
            "verified_public": False,
            "status": "retry_pending",
        })
        save_ledger(ledger)

    # If YouTube accepted an upload just before a runner crashed, stored markers
    # (current slot marker plus attempt history) recover it before any re-upload,
    # even when a newer long-form video has since become the latest source.
    recovered = recover_stored_marker_upload(yt, args.channel, entry, ledger, slot_key)
    if recovered is not None:
        return recovered
    attempt = max(1, int(entry.get("attempt", 1)))

    work = ROOT / ".shorts-work"
    work.mkdir(exist_ok=True)
    recovered_source = None
    source, recovered_source = select_source_for_slot(
        yt, args.channel, work, args.source_file,
        getattr(args, "source_video_id", None),
    )
    if owner_clone_required() and not owner_clone_source_is_eligible(args.channel, str(source["id"])):
        raise RuntimeError(
            f"Short source {source['id']} on {args.channel} lacks verified approved owner "
            "master-voice provenance; refusing to create or upload a Short from it."
        )

    # Search for a prior upload carrying this attempt's hidden idempotency marker.
    # If a runner died after YouTube accepted the upload but before saving its ID,
    # this finds it and resumes verification instead of uploading a duplicate.
    for _ in range(10):
        marker_value = marker(args.channel, args.date, args.slot, source["id"], attempt)
        existing = find_existing_marker(yt, args.channel, marker_value)
        if not existing:
            break
        if is_verified_public(existing):
            record_verified(ledger, slot_key, source, existing, marker_value)
            print("RECOVERED_EXISTING_PUBLIC_SHORT", existing["id"])
            return 0
        if not is_terminal_failure(existing):
            entry.update({
                "attempt": attempt,
                "marker": marker_value,
                "short_video_id": existing["id"],
                "status": "processing",
                "source_video_id": source["id"],
                "source_title": source["title"],
            })
            save_ledger(ledger)
            verified_row = verify_public(yt, existing["id"])
            record_verified(ledger, slot_key, source, verified_row, marker_value)
            print("RECOVERED_EXISTING_PROCESSING_SHORT", existing["id"])
            return 0
        append_attempt_history(entry, "idempotency marker belongs to a terminally failed upload")
        attempt += 1
        entry.update({"attempt": attempt, "short_video_id": None, "status": "retry_pending"})
        save_ledger(ledger)
    else:
        raise RuntimeError("Exceeded 10 terminal Shorts upload attempts for this slot")

    marker_value = marker(args.channel, args.date, args.slot, source["id"], attempt)
    entry.update({
        "attempt": attempt,
        "marker": marker_value,
        "source_video_id": source["id"],
        "source_title": source["title"],
        "status": "rendering",
        "short_video_id": None,
        "verified_public": False,
        "last_attempt_at": datetime.now(timezone.utc).isoformat(),
    })
    save_ledger(ledger)

    if recovered_source is not None:
        source_file = recovered_source
    elif args.source_file != "__latest_retained__":
        source_file = Path(args.source_file).expanduser().resolve()
        if not source_file.is_file() or source_file.stat().st_size < 1_000_000:
            raise RuntimeError(f"Original long-form render artifact is missing or invalid: {source_file}")
    else:
        raise RuntimeError(
            f"No retained original MP4 is available for source {source['id']}; "
            "the Shorts worker does not scrape YouTube. Preserve the long-form MP4 "
            "in its checksum-verified source release before generating Shorts."
        )

    words = transcribe(source_file)
    # A failed attempt for this same slot may reuse its own segment. Segments from
    # every other successful or pending slot remain excluded across both channels.
    used_ranges = [
        (float(value.get("clip_start", 0)), float(value.get("clip_end", 0)))
        for key, value in ledger["slots"].items()
        if key != slot_key
        and value.get("source_video_id") == source["id"]
        and value.get("clip_start") is not None
        and value.get("clip_end") is not None
    ]
    used_texts = [
        str(value.get("clip_text") or "")
        for key, value in ledger["slots"].items()
        if key != slot_key and value.get("source_video_id") == source["id"]
        and str(value.get("clip_text") or "").strip()
    ]
    clip_text, start, end, selected_words, clip_analysis = select_clip_with_analysis(
        words, source["duration"], used_ranges=used_ranges, used_texts=used_texts
    )
    edit_plan = build_short_edit_plan(
        args.channel, args.slot, args.date, source, start, end, words, clip_analysis
    )
    edit_plan_path = work / f"{args.channel}-{args.date}-{args.slot}-edit-plan.json"
    edit_plan_path.write_text(json.dumps(edit_plan, ensure_ascii=False, indent=2), encoding="utf-8")
    clip_number = 1 if args.slot == "first" else 2
    output = work / f"{args.channel}-{args.date}-{args.slot}.mp4"
    render_clip(source_file, words, start, end, output, work)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(output)],
        capture_output=True, text=True, check=True,
    )
    rendered_duration = float(probe.stdout.strip())
    if not (CLIP_MIN_SECONDS <= rendered_duration <= 60):
        raise RuntimeError(
            f"Rendered Short duration is outside the 25-60 second gate: {rendered_duration:.2f}s"
        )
    entry.update({
        "clip_start": start,
        "clip_end": end,
        "clip_text": clip_text,
        "clip_analysis": clip_analysis,
        "edit_plan_file": edit_plan_path.name,
        "status": "rendered",
        "rendered_duration": rendered_duration,
        "last_attempt_at": datetime.now(timezone.utc).isoformat(),
    })
    save_ledger(ledger)
    if args.dry_run:
        title = validated_short_title(clip_text, source, clip_analysis)
        print(f"SHORT_TITLE {title}")
        print(
            f"SHORT_DRY_RUN_OK channel={args.channel} source={source['id']} "
            f"start={start:.1f} end={end:.1f} title={title} file={output}"
        )
        return 0

    from youtube_quota import defer_until_iso, is_quota_exceeded_error, slot_allowed

    longform_ledger = {}
    if LONGFORM_LEDGER.is_file():
        longform_ledger = json.loads(LONGFORM_LEDGER.read_text(encoding="utf-8"))
    allowed, quota_reason = slot_allowed(
        "shorts", args.channel, args.slot, longform=longform_ledger, shorts=ledger
    )
    if not allowed:
        entry.update({
            "status": "quota_deferred",
            "quota_deferred": True,
            "quota_defer_until": defer_until_iso(),
            "quota_reason": quota_reason,
            "verified_public": False,
        })
        save_ledger(ledger)
        print(f"SHORT_QUOTA_DEFERRED channel={args.channel} slot={args.slot}: {quota_reason}")
        return 0

    if owner_clone_required() and not owner_clone_source_is_eligible(args.channel, str(source["id"])):
        raise RuntimeError(
            f"Short source {source['id']} on {args.channel} lacks verified approved owner "
            "master-voice provenance; refusing to upload."
        )

    already = channel_date_short_uploads(ledger, args.channel, args.date, exclude_slot=args.slot)
    if already >= SHORTS_PER_CHANNEL_PER_DAY:
        raise RuntimeError(
            f"{args.channel} already has {already} Shorts for {args.date}; "
            f"the {SHORTS_PER_CHANNEL_PER_DAY}-per-channel-per-day cap blocks another upload"
        )

    # Re-check stored markers immediately before insert so a concurrent recovery
    # cannot publish the same slot twice after rendering finished.
    recovered = recover_stored_marker_upload(yt, args.channel, entry, ledger, slot_key)
    if recovered is not None:
        return recovered

    entry["status"] = "uploading"
    save_ledger(ledger)
    try:
        video_id = upload(
            yt, args.channel, output, source, slot_key, marker_value, clip_number,
            clip_text=clip_text, analysis=clip_analysis,
        )
    except Exception as exc:
        if is_quota_exceeded_error(exc):
            entry.update({
                "status": "quota_deferred",
                "quota_deferred": True,
                "quota_defer_until": defer_until_iso(),
                "quota_reason": f"YouTube quotaExceeded: {exc}",
                "verified_public": False,
            })
            # Quota deferral must not consume a Shorts retry attempt.
            entry["recovery_attempts"] = max(0, int(entry.get("recovery_attempts") or 1) - 1)
            save_ledger(ledger)
            print(f"SHORT_QUOTA_DEFERRED channel={args.channel} slot={args.slot}: quotaExceeded")
            return 0
        raise
    entry.update({
        "short_video_id": video_id,
        "verified_public": False,
        "status": "processing",
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    })
    save_ledger(ledger)

    verified_row = verify_public(yt, video_id)
    record_verified(ledger, slot_key, source, verified_row, marker_value)
    print(
        f"SHORT_PUBLIC_VERIFIED channel={args.channel} source={source['id']} "
        f"short={video_id} duration={rendered_duration:.1f}s"
    )
    return 0


def due_overdue_slots(now=None, ledger=None):
    """Return due-but-unverified slots oldest first, retaining every missed day."""
    tz = ZoneInfo("Africa/Nairobi")
    now = now or datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)
    if ledger is None:
        ledger = load_ledger()
    candidates = []
    day = RECOVERY_START_DATE
    while day <= now.date():
        for channel, slot, slot_time in SHORTS_SCHEDULE:
            due_at = datetime.combine(day, slot_time, tzinfo=tz)
            if due_at > now:
                continue
            key = f"{channel}:{day.isoformat()}:{slot}"
            entry = ledger["slots"].get(key, {})
            if entry.get("verified_public") is True:
                continue
            if channel == "astrotobby" and custom_short_occupies_slot(entry):
                continue
            if channel_date_short_uploads(ledger, channel, day.isoformat()) >= SHORTS_PER_CHANNEL_PER_DAY:
                continue
            if entry.get("status") == "quota_deferred":
                defer_until = entry.get("quota_defer_until")
                try:
                    until = datetime.fromisoformat(str(defer_until).replace("Z", "+00:00"))
                    if until.tzinfo is None:
                        until = until.replace(tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) < until.astimezone(timezone.utc):
                        continue
                except (TypeError, ValueError):
                    continue
            last_attempt = entry.get("last_attempt_at")
            if last_attempt:
                try:
                    last = datetime.fromisoformat(last_attempt)
                    if last.tzinfo is None:
                        last = last.replace(tzinfo=timezone.utc)
                    if now.astimezone(timezone.utc) - last.astimezone(timezone.utc) < RECOVERY_RETRY_COOLDOWN:
                        continue
                except (TypeError, ValueError):
                    # A malformed timestamp must not cause an aggressive retry loop.
                    continue
            candidates.append({
                "channel": channel,
                "date": day.isoformat(),
                "slot": slot,
                "due_at": due_at,
                "slot_key": key,
            })
        day += timedelta(days=1)
    return sorted(candidates, key=lambda item: item["due_at"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", choices=CHANNELS)
    ap.add_argument("--date", help="Kenya local date YYYY-MM-DD")
    ap.add_argument("--slot", choices=("first", "second"))
    ap.add_argument("--dry-run", action="store_true", help="render and validate without uploading")
    ap.add_argument("--source-file", default="__latest_retained__", help="retained original render MP4 path; omitted means restore the newest archived public source")
    ap.add_argument("--source-video-id", default="", help="exact authenticated YouTube source ID when the workflow resolves an archived MP4")
    ap.add_argument("--recover-overdue", action="store_true", help="process the oldest due but unverified daily slot")
    ap.add_argument(
        "--scheduled-slot-date",
        metavar="CRON",
        help="print the Kenya slot date for a GitHub schedule, including runs delayed past midnight",
    )
    args = ap.parse_args()

    # Every production entry point, including hourly overdue recovery, uses only
    # source video narrated by the owner's cloned voice.
    os.environ["REQUIRE_CLONED_VOICE"] = "true"

    if args.scheduled_slot_date:
        print(scheduled_slot_date(args.scheduled_slot_date))
        return 0

    if args.recover_overdue:
        ledger = load_ledger()
        candidates = due_overdue_slots(ledger=ledger)
        if not candidates:
            print("NO_OVERDUE_SHORTS_SLOTS")
            return 0
        failures = []
        deferred = []
        for slot in candidates:
            print(
                f"RECOVERING_OVERDUE_SHORT channel={slot['channel']} "
                f"date={slot['date']} slot={slot['slot']}"
            )
            recovery_args = argparse.Namespace(
                channel=slot["channel"],
                date=slot["date"],
                slot=slot["slot"],
                dry_run=False,
                source_file="__latest_retained__",
                source_video_id=None,
                recovery=True,
            )
            try:
                execute_slot(recovery_args)
                refreshed = load_ledger()
                slot_key = slot.get("slot_key") or f"{slot['channel']}:{slot['date']}:{slot['slot']}"
                entry = (refreshed.get("slots") or {}).get(slot_key, {})
                if entry.get("status") == "quota_deferred" or entry.get("quota_deferred"):
                    deferred.append(slot["slot_key"])
                    print(
                        f"OVERDUE_SHORT_SLOT_QUOTA_DEFERRED channel={slot['channel']} "
                        f"date={slot['date']} slot={slot['slot']}"
                    )
                    continue
                print(
                    f"RECOVERED_OVERDUE_SHORT channel={slot['channel']} "
                    f"date={slot['date']} slot={slot['slot']}"
                )
                return 0
            except Exception as exc:
                failures.append(
                    f"{slot['channel']}:{slot['date']}:{slot['slot']} "
                    f"{type(exc).__name__}: {str(exc)[:180]}"
                )
                print(
                    f"OVERDUE_SHORT_SLOT_FAILED channel={slot['channel']} "
                    f"date={slot['date']} slot={slot['slot']} "
                    f"error={type(exc).__name__}"
                )
        if deferred and not failures:
            print("NO_OVERDUE_SHORTS_SLOTS_RECOVERED quota_deferred=" + ",".join(deferred))
            return 0
        raise RuntimeError(
            "Every due Shorts slot failed recovery: " + " | ".join(failures[:6])
        )

    if not args.channel or not args.date or not args.slot:
        ap.error("--channel, --date and --slot are required unless --recover-overdue is used")
    recovery_args = argparse.Namespace(**vars(args), recovery=False)
    return execute_slot(recovery_args)


if __name__ == "__main__":
    raise SystemExit(main())
