#!/usr/bin/env python3
"""Schedule custom cloned-voice YouTube Shorts on Astro Tobby only.

Reads a batch manifest and a directory of MP4 files. Dry-run is the default;
pass --live to call videos.insert. Uploads are always private with a future
publishAt so YouTube, not this script, makes them public.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER = ROOT / "whop-clipper" / "state" / "shorts" / "ledger.json"
EAT = ZoneInfo("Africa/Nairobi")
SLOT_BY_EAT_TIME = {
    (11, 30): "first",
    (16, 30): "second",
}

ASTRO_TOBBY_CHANNEL_ID = "UCxndvpcFaVhN1bJxgWIjG_A"
ASTRO_TOBBY_TITLE = "Astro Tobby"
DIJITOL_NOMAD_CHANNEL_ID = "UCE_cklDludc6nkU1_4K6JzA"
DIJITOL_NOMAD_TITLE = "DIJITOL NOMAD"

MIN_MP4_BYTES = 500 * 1024
MIN_MEAN_VOLUME_DB = -28.0
DEFAULT_MAX_UPLOADS = 4
SHORTS_URL = "https://youtube.com/shorts/{video_id}"
MEAN_VOLUME_RE = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")


class ScheduleError(RuntimeError):
    """Raised when a batch cannot be scheduled safely."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_publish_at_utc(value: Any, now: datetime | None = None) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ScheduleError("publish_at_utc is missing")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ScheduleError(f"publish_at_utc is not valid ISO-8601: {value}") from exc
    if parsed.tzinfo is None:
        raise ScheduleError("publish_at_utc must include a UTC timezone")
    if parsed.utcoffset() != timedelta(0):
        raise ScheduleError("publish_at_utc must be UTC")
    instant = parsed.astimezone(timezone.utc).replace(microsecond=0)
    current = now or utc_now()
    if instant <= current:
        raise ScheduleError(f"publish_at_utc must be in the future: {value}")
    return instant


def format_publish_at_utc(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def reject_hashtags(title: str, description: str) -> None:
    if "#" in title:
        raise ScheduleError("title contains a # hashtag")
    if "#" in description:
        raise ScheduleError("description contains a # hashtag")


def media_filename(item: dict[str, Any]) -> str:
    raw = item.get("filename") or item.get("media_path_cloned_voice") or ""
    name = Path(str(raw)).name
    if not name or name in {".", ".."}:
        raise ScheduleError(f"item {item.get('id')!r} is missing filename or media_path_cloned_voice")
    if not name.lower().endswith(".mp4"):
        raise ScheduleError(f"item {item.get('id')!r} media must be an MP4 file")
    return name


def resolve_media_path(item: dict[str, Any], media_dir: Path) -> Path:
    name = media_filename(item)
    direct = media_dir / name
    if direct.is_file():
        return direct
    matches = sorted(path for path in media_dir.rglob(name) if path.is_file())
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ScheduleError(f"MP4 is missing: {name}")
    raise ScheduleError(f"MP4 filename is ambiguous: {name}")


def _run_media_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise ScheduleError(f"{args[0]} is required to inspect Shorts media") from exc


def probe_has_audio_stream(path: Path) -> bool:
    result = _run_media_command([
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
    ])
    if result.returncode != 0:
        raise ScheduleError(f"ffprobe could not read audio streams from {path.name}")
    return "audio" in result.stdout


def measure_mean_volume_db(path: Path) -> float:
    result = _run_media_command([
        "ffmpeg", "-hide_banner", "-i", str(path),
        "-af", "volumedetect", "-f", "null", "-",
    ])
    match = MEAN_VOLUME_RE.search(result.stderr or "")
    if not match:
        raise ScheduleError(f"ffmpeg volumedetect could not measure mean volume for {path.name}")
    return float(match.group(1))


def inspect_media(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ScheduleError(f"MP4 is missing: {path.name}")
    size = path.stat().st_size
    if size <= MIN_MP4_BYTES:
        raise ScheduleError(
            f"MP4 {path.name} is {size} bytes; cloned-voice masters must be larger than 500 KB"
        )
    if not probe_has_audio_stream(path):
        raise ScheduleError(f"MP4 {path.name} has no audio stream")
    mean_volume = measure_mean_volume_db(path)
    if mean_volume <= MIN_MEAN_VOLUME_DB:
        raise ScheduleError(
            f"MP4 {path.name} mean volume is {mean_volume} dB; "
            "unvoiced or music-only masters at or below -28 dB are refused"
        )
    return {"path": path, "size": size, "mean_volume_db": mean_volume}


def load_manifest(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ScheduleError(f"manifest is missing: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ScheduleError(f"manifest is not valid JSON: {path}") from exc
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        raise ScheduleError("manifest must contain a non-empty items list")
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ScheduleError(f"manifest item {index} is not an object")
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            raise ScheduleError(f"manifest item {index} is missing id")
        if item_id in seen:
            raise ScheduleError(f"manifest contains duplicate item id {item_id}")
        seen.add(item_id)
        title = str(item.get("title") or "").strip()
        description = str(item.get("description") or "")
        if not title:
            raise ScheduleError(f"item {item_id} is missing title")
        cleaned.append({
            "id": item_id,
            "title": title,
            "description": description,
            "publish_at_utc": item.get("publish_at_utc"),
            "publish_at_eat": str(item.get("publish_at_eat") or "").strip(),
            "filename": item.get("filename"),
            "media_path_cloned_voice": item.get("media_path_cloned_voice"),
        })
    return cleaned


def empty_state() -> dict[str, Any]:
    return {"channel_id": ASTRO_TOBBY_CHANNEL_ID, "items": []}


def load_state(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return empty_state()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ScheduleError(f"state file is not valid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise ScheduleError("state file must be a JSON object")
    channel_id = str(payload.get("channel_id") or ASTRO_TOBBY_CHANNEL_ID)
    if channel_id != ASTRO_TOBBY_CHANNEL_ID:
        raise ScheduleError("state file is not assigned to Astro Tobby")
    raw_items = payload.get("items") or []
    records: list[dict[str, Any]] = []
    if isinstance(raw_items, dict):
        iterable = raw_items.values()
    elif isinstance(raw_items, list):
        iterable = raw_items
    else:
        raise ScheduleError("state file items must be a list or object")
    seen: set[str] = set()
    for item in iterable:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        video_id = str(item.get("video_id") or "").strip()
        if not item_id or not video_id or item_id in seen:
            continue
        seen.add(item_id)
        records.append({
            "id": item_id,
            "video_id": video_id,
            "url": str(item.get("url") or SHORTS_URL.format(video_id=video_id)),
            "publish_at_utc": str(item.get("publish_at_utc") or ""),
            "publish_at_eat": str(item.get("publish_at_eat") or ""),
        })
    return {"channel_id": ASTRO_TOBBY_CHANNEL_ID, "items": records}


def scheduled_ids(state: dict[str, Any]) -> set[str]:
    return {str(item["id"]) for item in state.get("items") or []}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "channel_id": ASTRO_TOBBY_CHANNEL_ID,
        "updated_at_utc": format_publish_at_utc(utc_now()),
        "items": list(state.get("items") or []),
    }
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def kenya_slot_for_publish_at(publish_at_utc: str) -> tuple[str, str] | None:
    instant = parse_publish_at_utc(publish_at_utc, now=datetime(1970, 1, 1, tzinfo=timezone.utc))
    local = instant.astimezone(EAT)
    slot = SLOT_BY_EAT_TIME.get((local.hour, local.minute))
    if not slot or local.second:
        return None
    return local.date().isoformat(), slot


def load_shorts_ledger(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"slots": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ScheduleError(f"Shorts ledger is not valid JSON: {path}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("slots"), dict):
        raise ScheduleError("Shorts ledger is missing its slots map")
    return payload


def save_shorts_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    backup = path.with_suffix(path.suffix + ".bak")
    try:
        if path.exists():
            backup.write_bytes(path.read_bytes())
    except OSError:
        pass
    tmp.replace(path)


def custom_short_occupies_slot(entry: dict[str, Any] | None) -> bool:
    if not isinstance(entry, dict):
        return False
    video_id = str(entry.get("short_video_id") or "").strip()
    status = str(entry.get("status") or "").strip()
    marked = entry.get("custom_cloned_voice") is True or entry.get("source_kind") == "custom_cloned_voice"
    return bool(video_id) and status == "scheduled" and marked


def slot_already_taken(entry: dict[str, Any] | None) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("verified_public") is True:
        return True
    if str(entry.get("short_video_id") or "").strip():
        return True
    return custom_short_occupies_slot(entry)


def record_scheduled_slot(
    ledger_path: Path,
    *,
    kenya_date: str,
    slot: str,
    video_id: str,
    publish_at_utc: str,
    publish_at_eat: str,
) -> None:
    ledger = load_shorts_ledger(ledger_path)
    key = f"astrotobby:{kenya_date}:{slot}"
    existing = ledger["slots"].get(key) or {}
    existing_id = str(existing.get("short_video_id") or "").strip()
    if existing_id and existing_id != video_id:
        raise ScheduleError(
            f"Astro Tobby slot {key} is already occupied by {existing_id}; refusing to overwrite it"
        )
    ledger["slots"][key] = {
        **existing,
        "status": "scheduled",
        "short_video_id": video_id,
        "verified_public": False,
        "custom_cloned_voice": True,
        "source_kind": "custom_cloned_voice",
        "publish_at_utc": publish_at_utc,
        "publish_at_eat": publish_at_eat,
        "youtube_url": SHORTS_URL.format(video_id=video_id),
        "scheduled_at": datetime.now(timezone.utc).isoformat(),
    }
    save_shorts_ledger(ledger_path, ledger)
    print(f"SHORTS_LEDGER_SLOT_RECORDED {key} video_id={video_id}")


def validate_item(
    item: dict[str, Any],
    media_dir: Path,
    now: datetime,
    inspector: Callable[[Path], dict[str, Any]] = inspect_media,
) -> dict[str, Any]:
    reject_hashtags(item["title"], item["description"])
    publish_at = parse_publish_at_utc(item.get("publish_at_utc"), now=now)
    media_path = resolve_media_path(item, media_dir)
    media = inspector(media_path)
    return {
        **item,
        "publish_at_utc": format_publish_at_utc(publish_at),
        "media_path": media_path,
        "mean_volume_db": media.get("mean_volume_db"),
    }


def verify_astro_tobby_channel(youtube: Any) -> str:
    response = youtube.channels().list(part="id,snippet", mine=True).execute()
    items = response.get("items") or []
    ids = [str(item.get("id") or "") for item in items]
    titles = [str((item.get("snippet") or {}).get("title") or "") for item in items]
    if DIJITOL_NOMAD_CHANNEL_ID in ids or any(
        title.casefold() == DIJITOL_NOMAD_TITLE.casefold() for title in titles
    ):
        raise ScheduleError(
            "Authenticated YouTube channel is DIJITOL NOMAD; "
            "this scheduler uploads only to Astro Tobby (UCxndvpcFaVhN1bJxgWIjG_A)"
        )
    if ASTRO_TOBBY_CHANNEL_ID not in ids:
        found = ", ".join(cid for cid in ids if cid) or "none"
        raise ScheduleError(
            "Authenticated YouTube channel ID is not Astro Tobby "
            f"(UCxndvpcFaVhN1bJxgWIjG_A); found {found}"
        )
    extras = [cid for cid in ids if cid and cid != ASTRO_TOBBY_CHANNEL_ID]
    if extras:
        raise ScheduleError(
            "Authenticated YouTube account owns a channel other than Astro Tobby; aborting"
        )
    return ASTRO_TOBBY_CHANNEL_ID


def build_insert_body(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "snippet": {
            "title": item["title"][:100],
            "description": item["description"][:4900],
            "categoryId": "28",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": item["publish_at_utc"],
            "selfDeclaredMadeForKids": False,
        },
    }


def upload_short(youtube: Any, media_path: Path, body: dict[str, Any]) -> str:
    from googleapiclient.http import MediaFileUpload

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=MediaFileUpload(str(media_path), chunksize=8 * 1024 * 1024, resumable=True),
    )
    response = None
    while response is None:
        _, response = request.next_chunk()
    video_id = str((response or {}).get("id") or "").strip()
    if not video_id:
        raise ScheduleError("YouTube videos.insert returned no video id")
    return video_id


def load_astro_tobby_youtube() -> Any:
    sys.path.insert(0, str(SCRIPTS))
    from youtube_oauth_credentials import (
        CredentialError,
        persist_working_file,
        select_working_credentials,
    )
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    try:
        selected = select_working_credentials("astrotobby")
    except CredentialError as exc:
        raise ScheduleError(str(exc)) from exc
    persist_working_file("astrotobby", selected)
    credentials = Credentials(
        token=selected["access_token"],
        refresh_token=selected["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=selected["client_id"],
        client_secret=selected["client_secret"],
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    verify_astro_tobby_channel(youtube)
    print(
        "OAUTH_CHANNEL_VERIFIED astrotobby "
        + ASTRO_TOBBY_CHANNEL_ID
        + " source="
        + str(selected.get("source") or "unknown")
    )
    return youtube


def print_summary(rows: list[dict[str, Any]], live: bool) -> None:
    mode = "LIVE" if live else "DRY-RUN"
    print(f"ASTRO_TOBBY_CUSTOM_SHORTS_SUMMARY mode={mode} channel={ASTRO_TOBBY_CHANNEL_ID}")
    print(f"{'id':<28} {'status':<12} {'video_id':<14} {'publish_at_utc':<22} url")
    for row in rows:
        print(
            f"{row.get('id', ''):<28} {row.get('status', ''):<12} "
            f"{row.get('video_id', '-'):<14} {row.get('publish_at_utc', ''):<22} "
            f"{row.get('url', '-')}"
        )


def schedule_batch(
    *,
    manifest_path: Path,
    media_dir: Path,
    state_path: Path | None,
    max_uploads: int,
    live: bool,
    youtube: Any | None = None,
    now: datetime | None = None,
    inspector: Callable[[Path], dict[str, Any]] = inspect_media,
    uploader: Callable[[Any, Path, dict[str, Any]], str] = upload_short,
    youtube_loader: Callable[[], Any] = load_astro_tobby_youtube,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    if max_uploads < 1:
        raise ScheduleError("--max-uploads must be a positive integer")
    current = now or utc_now()
    items = load_manifest(manifest_path)
    state = load_state(state_path)
    already = scheduled_ids(state)
    pending = [item for item in items if item["id"] not in already]
    skipped = [item for item in items if item["id"] in already]

    validated: list[dict[str, Any]] = []
    for item in pending:
        validated.append(validate_item(item, media_dir, current, inspector=inspector))

    selected = validated[:max_uploads]
    deferred = validated[max_uploads:]

    mapped_slots: dict[tuple[str, str], str] = {}
    for item in selected:
        mapped = kenya_slot_for_publish_at(item["publish_at_utc"])
        if not mapped:
            continue
        if mapped in mapped_slots:
            raise ScheduleError(
                f"two custom Shorts map to the same Astro Tobby slot {mapped[0]} {mapped[1]}"
            )
        mapped_slots[mapped] = item["id"]
        if live and ledger_path is not None:
            existing = (load_shorts_ledger(ledger_path).get("slots") or {}).get(
                f"astrotobby:{mapped[0]}:{mapped[1]}"
            ) or {}
            if slot_already_taken(existing):
                raise ScheduleError(
                    f"Astro Tobby slot astrotobby:{mapped[0]}:{mapped[1]} is already fulfilled"
                )

    client = youtube
    if live and selected:
        if client is None:
            client = youtube_loader()
        else:
            verify_astro_tobby_channel(client)

    summary_rows: list[dict[str, Any]] = []
    for item in skipped:
        record = next(entry for entry in state["items"] if entry["id"] == item["id"])
        summary_rows.append({
            "id": item["id"],
            "status": "skipped",
            "video_id": record["video_id"],
            "publish_at_utc": record.get("publish_at_utc") or item.get("publish_at_utc") or "",
            "url": record.get("url") or SHORTS_URL.format(video_id=record["video_id"]),
        })

    uploaded = 0
    for item in selected:
        body = build_insert_body(item)
        if body["status"]["privacyStatus"] != "private" or not body["status"].get("publishAt"):
            raise ScheduleError("refusing to upload a Short that is not private and scheduled")
        if not live:
            summary_rows.append({
                "id": item["id"],
                "status": "dry-run",
                "video_id": "-",
                "publish_at_utc": item["publish_at_utc"],
                "url": "-",
            })
            continue
        video_id = uploader(client, item["media_path"], body)
        record = {
            "id": item["id"],
            "video_id": video_id,
            "url": SHORTS_URL.format(video_id=video_id),
            "publish_at_utc": item["publish_at_utc"],
            "publish_at_eat": item.get("publish_at_eat") or "",
        }
        state["items"].append(record)
        if state_path is not None:
            save_state(state_path, state)
        mapped = kenya_slot_for_publish_at(item["publish_at_utc"])
        if ledger_path is not None and mapped:
            record_scheduled_slot(
                ledger_path,
                kenya_date=mapped[0],
                slot=mapped[1],
                video_id=video_id,
                publish_at_utc=item["publish_at_utc"],
                publish_at_eat=item.get("publish_at_eat") or "",
            )
        uploaded += 1
        summary_rows.append({
            "id": item["id"],
            "status": "scheduled",
            "video_id": video_id,
            "publish_at_utc": item["publish_at_utc"],
            "url": record["url"],
        })

    for item in deferred:
        summary_rows.append({
            "id": item["id"],
            "status": "deferred",
            "video_id": "-",
            "publish_at_utc": item["publish_at_utc"],
            "url": "-",
        })

    if state_path is not None and live:
        save_state(state_path, state)

    print_summary(summary_rows, live=live)
    print(
        f"ASTRO_TOBBY_CUSTOM_SHORTS_DONE uploaded={uploaded} "
        f"skipped={len(skipped)} deferred={len(deferred)} live={str(live).lower()}"
    )
    return {
        "uploaded": uploaded,
        "skipped": len(skipped),
        "deferred": len(deferred),
        "rows": summary_rows,
        "state": state,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--media-dir", required=True, type=Path)
    parser.add_argument("--state-file", type=Path, default=Path("state.json"))
    parser.add_argument("--max-uploads", type=int, default=DEFAULT_MAX_UPLOADS)
    parser.add_argument(
        "--ledger-file",
        type=Path,
        default=DEFAULT_LEDGER,
        help="Shorts ledger updated only after a successful live schedule.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call YouTube videos.insert. Omit this flag to dry-run.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        schedule_batch(
            manifest_path=args.manifest,
            media_dir=args.media_dir,
            state_path=args.state_file,
            max_uploads=args.max_uploads,
            live=args.live,
            ledger_path=args.ledger_file,
        )
    except ScheduleError as exc:
        print("ASTRO_TOBBY_CUSTOM_SHORTS_ERROR: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
