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
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "whop-clipper" / "state" / "shorts"
LEDGER = STATE / "ledger.json"
TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
CHANNELS = {
    "astrotobby": {"title": "Astro Tobby", "id": "UCxndvpcFaVhN1bJxgWIjG_A", "oauth": "ASTRO_TOBBY.json"},
    "digital_nomad": {"title": "DIJITOL NOMAD", "id": "UCE_cklDludc6nkU1_4K6JzA", "oauth": "DIJITOL_NOMAD.json"},
}
CLIP_MIN_SECONDS = 25
CLIP_MAX_SECONDS = 55


def run(args: list[str], **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def load_credentials(channel: str):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    path = TOKEN_DIR / CHANNELS[channel]["oauth"]
    if not path.is_file():
        raise RuntimeError(f"Restored OAuth file missing for {CHANNELS[channel]['title']}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("channel_id") != CHANNELS[channel]["id"]:
        raise RuntimeError("OAuth credential file is assigned to the wrong YouTube channel")
    creds = Credentials(
        token=None, refresh_token=raw["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=raw["client_id"], client_secret=raw["client_secret"],
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    creds.refresh(Request())
    from googleapiclient.discovery import build
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    mine = yt.channels().list(part="id,snippet", mine=True).execute().get("items", [])
    if not any(x.get("id") == CHANNELS[channel]["id"] for x in mine):
        raise RuntimeError("OAuth identity does not own the selected channel")
    return yt


def parse_duration(value: str) -> int:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not m:
        return 0
    h, minute, sec = (int(x or 0) for x in m.groups())
    return h * 3600 + minute * 60 + sec


def latest_source(yt, channel: str) -> dict:
    channel_id = CHANNELS[channel]["id"]
    channel_data = yt.channels().list(part="contentDetails", id=channel_id).execute().get("items", [])
    if not channel_data:
        raise RuntimeError("Configured YouTube channel was not returned")
    playlist = channel_data[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    page = yt.playlistItems().list(part="snippet,contentDetails", playlistId=playlist, maxResults=50).execute()
    ids = [x.get("contentDetails", {}).get("videoId") for x in page.get("items", [])]
    ids = [x for x in ids if x]
    if not ids:
        raise RuntimeError("Channel uploads playlist is empty")
    rows = yt.videos().list(part="snippet,contentDetails,status", id=",".join(ids)).execute().get("items", [])
    now = datetime.now(timezone.utc)
    eligible = []
    for row in rows:
        snippet, status = row.get("snippet", {}), row.get("status", {})
        duration = parse_duration(row.get("contentDetails", {}).get("duration", ""))
        published = snippet.get("publishedAt", "")
        try:
            age = now - datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            continue
        if (snippet.get("channelId") == channel_id and status.get("privacyStatus") == "public"
                and duration >= 180):
            eligible.append((published, row, duration))
    if not eligible:
        raise RuntimeError("No public long-form source video is available on this channel")
    _, row, duration = max(eligible, key=lambda x: x[0])
    return {"id": row["id"], "title": row["snippet"]["title"], "duration": duration,
            "published_at": row["snippet"]["publishedAt"]}


def load_ledger():
    if not LEDGER.exists():
        return {"slots": {}}
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
        raise RuntimeError("Shorts ledger is corrupt; refusing to upload")
    return data


def save_ledger(data):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LEDGER)


def marker(channel: str, date: str, slot: str, source_id: str) -> str:
    digest = hashlib.sha256(f"{channel}|{date}|{slot}|{source_id}".encode()).hexdigest()[:16]
    return f"AI-GEMS-SHORT:{digest}"


def find_existing_marker(yt, channel: str, marker_value: str):
    uploads = yt.channels().list(part="contentDetails", id=CHANNELS[channel]["id"]).execute()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    page = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50).execute()
    ids = [x["contentDetails"]["videoId"] for x in page.get("items", []) if x.get("contentDetails", {}).get("videoId")]
    for start in range(0, len(ids), 50):
        rows = yt.videos().list(part="snippet,status,processingDetails", id=",".join(ids[start:start+50])).execute().get("items", [])
        for row in rows:
            snippet = row.get("snippet", {})
            if marker_value in (snippet.get("tags") or []) or marker_value in (snippet.get("description") or ""):
                return row
    return None


def transcribe(video: Path):
    from faster_whisper import WhisperModel
    model = WhisperModel(os.environ.get("SHORTS_WHISPER_MODEL", "tiny"), device="cpu", compute_type="int8")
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


def select_clip(words, duration: int, used_ranges=None):
    """Choose the strongest unused transcript window, avoiding prior Shorts from this source."""
    used_ranges = used_ranges or []
    candidates = []
    for start in range(0, max(1, duration - CLIP_MIN_SECONDS), 8):
        end = min(duration, start + CLIP_MAX_SECONDS)
        selected = [w for w in words if w["start"] >= start and w["end"] <= end]
        if len(selected) < 35:
            continue
        text = " ".join(w["text"] for w in selected)
        lower = text.casefold()
        rate = len(selected) / max(1, end - start)
        hook = sum(1 for term in ("why", "because", "secret", "mistake", "never", "best", "first", "problem", "actually", "here's", "imagine") if term in lower)
        punctuation = sum(text.count(p) for p in "?!")
        score = rate + hook * 0.8 + punctuation * 0.25
        candidates.append((score, start, end, selected, text))
    candidates.sort(reverse=True, key=lambda x: x[0])
    for candidate in candidates:
        _, start, end, selected, text = candidate
        if all(end <= old_start or start >= old_end for old_start, old_end in used_ranges):
            return text, start, end, selected
    raise RuntimeError("No unused transcript-rich moment remains in the latest source video")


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
        lines.extend([str(i//3+1), f"{stamp(group[0]['start']-start)} --> {stamp(group[-1]['end']-start)}",
                      " ".join(x["text"] for x in group), ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def render_clip(source: Path, words, start: int, end: int, out: Path, work: Path):
    srt = work / (out.stem + ".srt")
    write_srt(words, start, end, srt)
    subtitle_path = str(srt.resolve()).replace("\\", "/").replace(":", "\\:")
    vf = f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,subtitles='{subtitle_path}':force_style='FontName=Arial,FontSize=42,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=1,Alignment=2,MarginV=150'"
    run(["ffmpeg", "-y", "-ss", str(start), "-i", str(source), "-t", str(end-start),
         "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if not out.exists() or out.stat().st_size < 100_000:
        raise RuntimeError("FFmpeg did not produce a valid vertical Short")


def upload(yt, channel, clip: Path, source, slot_key, marker_value, clip_number):
    from googleapiclient.http import MediaFileUpload
    title = f"{source['title'][:65]} — Key Moment {clip_number} #Shorts"
    description = (
        f"A key moment from: {source['title']}\n"
        f"Watch the full video: https://youtu.be/{source['id']}\n\n"
        f"#Shorts #AI #Technology"
    )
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", choices=CHANNELS, required=True)
    ap.add_argument("--date", required=True, help="Kenya local date YYYY-MM-DD")
    ap.add_argument("--slot", required=True, choices=("first", "second"))
    ap.add_argument("--dry-run", action="store_true", help="render and validate without uploading")
    ap.add_argument("--source-file", default="__yt_dlp__", help="original render MP4 path, or __yt_dlp__ to fetch the public source")
    args = ap.parse_args()
    work = ROOT / ".shorts-work"
    work.mkdir(exist_ok=True)
    yt = load_credentials(args.channel)
    source = latest_source(yt, args.channel)
    marker_value = marker(args.channel, args.date, args.slot, source["id"])
    ledger = load_ledger()
    slot_key = f"{args.channel}:{args.date}:{args.slot}"
    existing_entry = ledger["slots"].get(slot_key)
    if existing_entry:
        existing_id = str(existing_entry.get("short_video_id") or "")
        if existing_id:
            rows = yt.videos().list(part="snippet,status,processingDetails", id=existing_id).execute().get("items", [])
            if rows:
                row = rows[0]
                if (row.get("status", {}).get("privacyStatus") == "public"
                        and row.get("processingDetails", {}).get("processingStatus") == "succeeded"):
                    existing_entry["verified_public"] = True
                    existing_entry["verified_at"] = datetime.now(timezone.utc).isoformat()
                    save_ledger(ledger)
                    print("SLOT_ALREADY_VERIFIED", existing_id)
                    return 0
            raise RuntimeError("This daily slot already has an upload; it is not yet verified public. Refusing a duplicate.")
        raise RuntimeError("This daily slot is already reserved in the ledger; refusing a second upload.")
    existing = find_existing_marker(yt, args.channel, marker_value)
    if existing:
        if (existing.get("status", {}).get("privacyStatus") == "public"
                and existing.get("processingDetails", {}).get("processingStatus") == "succeeded"):
            ledger["slots"][f"{args.channel}:{args.date}:{args.slot}"] = {
                "source_video_id": source["id"], "short_video_id": existing["id"],
                "verified_public": True, "marker": marker_value, "recovered": True,
                "verified_at": datetime.now(timezone.utc).isoformat(),
            }
            save_ledger(ledger)
            print("RECOVERED_EXISTING_PUBLIC_SHORT", existing["id"])
            return 0
        raise RuntimeError("A matching slot upload already exists but is not verified public; refusing duplicate upload")
    if args.source_file != "__yt_dlp__":
        source_file = Path(args.source_file).expanduser().resolve()
        if not source_file.is_file() or source_file.stat().st_size < 1_000_000:
            raise RuntimeError(f"Original long-form render artifact is missing or invalid: {source_file}")
    else:
        import yt_dlp
        source_file = work / f"{source['id']}.mp4"
        options = {
            "format": "bv*[height<=1080]+ba/b[height<=1080]",
            "merge_output_format": "mp4",
            "outtmpl": str(source_file),
            "noplaylist": True,
            "quiet": True,
            "max_filesize": 2 * 1024 * 1024 * 1024,
            "extractor_args": {"youtube": {"player_client": ["tv", "web_safari"]}},
            "sleep_interval_requests": 2,
            "sleep_interval": 5,
            "max_sleep_interval": 15,
            "retries": 2,
            "fragment_retries": 2,
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={source['id']}"])
        except Exception as exc:
            raise RuntimeError(f"Could not fetch public source video using TV/Safari clients: {exc}") from exc
        if not source_file.exists():
            matches = list(work.glob(source["id"] + ".*"))
            if not matches:
                raise RuntimeError("yt-dlp completed without producing the source MP4")
            source_file = matches[0]
    words = transcribe(source_file)
    used_ranges = [(float(v.get("clip_start", 0)), float(v.get("clip_end", 0)))
                   for v in ledger["slots"].values()
                   if v.get("source_video_id") == source["id"] and v.get("clip_start") is not None]
    text, start, end, selected = select_clip(words, source["duration"], used_ranges)
    clip_number = 1 if args.slot == "first" else 2
    output = work / f"{args.channel}-{args.date}-{args.slot}.mp4"
    render_clip(source_file, words, start, end, output, work)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(output)], capture_output=True, text=True, check=True)
    rendered_duration = float(probe.stdout.strip())
    if not (CLIP_MIN_SECONDS <= rendered_duration <= 60):
        raise RuntimeError(f"Rendered Short duration is outside the 25-60 second gate: {rendered_duration:.2f}s")
    if args.dry_run:
        print(f"SHORT_DRY_RUN_OK channel={args.channel} source={source['id']} start={start:.1f} end={end:.1f} file={output}")
        return 0
    video_id = upload(yt, args.channel, output, source, args.slot, marker_value, clip_number)
    # Persist the upload ID immediately; if processing is delayed, the next run will
    # see this record/marker and will never upload a duplicate.
    ledger["slots"][f"{args.channel}:{args.date}:{args.slot}"] = {
        "source_video_id": source["id"], "source_title": source["title"],
        "short_video_id": video_id, "verified_public": False, "marker": marker_value,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "clip_start": start, "clip_end": end,
    }
    save_ledger(ledger)
    verified = verify_public(yt, video_id)
    ledger["slots"][f"{args.channel}:{args.date}:{args.slot}"]["verified_public"] = True
    ledger["slots"][f"{args.channel}:{args.date}:{args.slot}"]["verified_at"] = datetime.now(timezone.utc).isoformat()
    ledger["slots"][f"{args.channel}:{args.date}:{args.slot}"]["youtube_url"] = f"https://youtu.be/{video_id}"
    save_ledger(ledger)
    print(f"SHORT_PUBLIC_VERIFIED channel={args.channel} source={source['id']} short={video_id} duration={end-start:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
