#!/usr/bin/env python3
"""Smoke-test the real-footage provider chain without burning Coverr query quota.

A healthy Pexels, Pixabay, Coverr, or licensed Wikimedia Commons video is enough
to prove the pipeline has a usable moving-footage source. Coverr is deliberately
probed after the keyless alternatives so this workflow does not consume its
small query allowance while another provider is already healthy.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import imageio_ffmpeg
import requests

COVERR_URL = "https://api.coverr.co/videos"
PEXELS_URL = "https://api.pexels.com/v1/videos/search"
PIXABAY_URL = "https://pixabay.com/api/videos/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
QUERY = "developer laptop"
MAX_DOWNLOAD_BYTES = 120 * 1024 * 1024
FRAME_SIZE = (96, 54)
MIN_MOTION_SCORE = 2.0


def _stock_api_key(*names: str) -> str:
    """Return the first non-empty stock-media key. Presence only; never log values."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _safe_detail(response) -> str:
    try:
        return str(response.text or "").replace(os.environ.get("COVERR_API_KEY", ""), "[REDACTED]")[:200]
    except Exception:
        return ""


def _download_and_verify(candidate: dict) -> None:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    raw_url = str(candidate.get("url") or "")
    suffix = Path(urlparse(raw_url).path).suffix.lower()
    if suffix not in {".mp4", ".webm", ".mov", ".m4v", ".mkv", ".ogv", ".ogg", ".ogx", ".mpg", ".mpeg"}:
        suffix = ".mp4"

    with tempfile.TemporaryDirectory(prefix="footage-provider-smoke-") as temp_dir:
        video_path = Path(temp_dir) / ("footage" + suffix)
        response = requests.get(raw_url, stream=True, timeout=(5, 45))
        if response.status_code != 200:
            raise RuntimeError(f"video download returned HTTP {response.status_code}")
        total = 0
        with video_path.open("wb") as output:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("video exceeded the 120 MB smoke-test limit")
                output.write(chunk)
        if total < 10_000:
            raise RuntimeError("video download was empty or truncated")

        probe = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(video_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        metadata = probe.stderr or ""
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", metadata)
        if "Video:" not in metadata or not match:
            raise RuntimeError("download did not contain a readable video stream and duration")
        hours, minutes, seconds = match.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        if duration < 1.0:
            raise RuntimeError(f"video duration was too short ({duration:.2f}s)")

        raw_size = FRAME_SIZE[0] * FRAME_SIZE[1]
        frames = []
        for fraction in (0.10, 0.30, 0.50, 0.70, 0.90):
            timestamp = max(0.0, min(duration - 0.04, duration * fraction))
            decoded = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-ss", f"{timestamp:.3f}", "-i", str(video_path),
                    "-frames:v", "1", "-vf", "scale=96:54:flags=area,format=gray",
                    "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
                ],
                capture_output=True,
                timeout=25,
                check=False,
            )
            if decoded.returncode != 0 or len(decoded.stdout) < raw_size:
                raise RuntimeError("video frame decode failed")
            frames.append(decoded.stdout[:raw_size])

        changes = [
            sum(abs(a - b) for a, b in zip(left, right)) / raw_size
            for left, right in zip(frames, frames[1:])
        ]
        motion_score = sum(changes) / max(1, len(changes))
        if motion_score < MIN_MOTION_SCORE:
            raise RuntimeError(f"video did not show sufficient visible motion (score={motion_score:.2f})")

    print(
        f"Verified {candidate.get('provider', 'video')} clip "
        f"{candidate.get('id', 'unknown')}: {duration:.1f}s, motion={motion_score:.2f}."
    )


def _pexels_candidates(api_key: str) -> list[dict]:
    if not api_key:
        print("Pexels: no API key configured; skipping.")
        return []
    response = requests.get(
        PEXELS_URL,
        headers={"Authorization": api_key},
        params={"query": QUERY, "per_page": 15},
        timeout=(5, 20),
    )
    if response.status_code != 200:
        raise RuntimeError(f"Pexels search returned HTTP {response.status_code}")
    candidates = []
    for video in response.json().get("videos", []):
        files = [
            item for item in (video.get("video_files") or [])
            if isinstance(item, dict) and item.get("link") and item.get("width") and item.get("height")
        ]
        if not files:
            continue
        file_info = max(files, key=lambda item: int(item.get("width", 0)) * int(item.get("height", 0)))
        candidates.append({
            "id": f"pexels:{video.get('id')}",
            "provider": "Pexels",
            "url": file_info["link"],
        })
    print(f"Pexels: {len(candidates)} video candidate(s).")
    return candidates


def _pixabay_candidates(api_key: str) -> list[dict]:
    if not api_key:
        print("Pixabay: no API key configured; skipping.")
        return []
    response = requests.get(
        PIXABAY_URL,
        params={"key": api_key, "q": QUERY, "per_page": 15, "safesearch": "true", "order": "popular"},
        timeout=(5, 20),
    )
    if response.status_code != 200:
        raise RuntimeError(f"Pixabay search returned HTTP {response.status_code}")
    candidates = []
    for hit in response.json().get("hits", []):
        files = [
            item for item in (hit.get("videos") or {}).values()
            if isinstance(item, dict) and item.get("url") and item.get("width") and item.get("height")
        ]
        if not files:
            continue
        file_info = max(files, key=lambda item: int(item.get("width", 0)) * int(item.get("height", 0)))
        candidates.append({
            "id": f"pixabay:{hit.get('id')}",
            "provider": "Pixabay",
            "url": file_info["url"],
        })
    print(f"Pixabay: {len(candidates)} video candidate(s).")
    return candidates


def _coverr_candidates(api_keys: list[tuple[str, str]]) -> list[dict]:
    for label, api_key in api_keys:
        try:
            response = requests.get(
                COVERR_URL,
                headers={"x-api-key": api_key},
                params={
                    "query": QUERY,
                    "page": 0,
                    "page_size": 8,
                    "filter": "is_premium:false,is_ai_generated:false",
                    "sort": "popular",
                    "urls": "true",
                },
                timeout=(5, 20),
            )
            if response.status_code != 200:
                print(f"Coverr {label}: unavailable (HTTP {response.status_code}); trying fallback providers.")
                continue
            candidates = []
            for item in (response.json().get("hits") or []):
                if item.get("is_premium") is True or item.get("is_ai_generated") is True:
                    continue
                if any(item.get(flag) for flag in ("is_sponsored", "sponsored", "sponsor")):
                    continue
                urls = item.get("urls") or {}
                video_url = urls.get("mp4_download") or urls.get("mp4")
                if video_url:
                    candidates.append({
                        "id": f"coverr:{item.get('id')}",
                        "provider": "Coverr",
                        "url": video_url,
                    })
            print(f"Coverr {label}: {len(candidates)} free, non-AI video candidate(s).")
            if candidates:
                return candidates
        except Exception as exc:
            print(f"Coverr {label}: {type(exc).__name__}; trying fallback providers.")
    return []


def _commons_candidates() -> list[dict]:
    response = requests.get(
        COMMONS_URL,
        params={
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": "computer filetype:video",
            "gsrnamespace": 6,
            "gsrlimit": 30,
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|size|mime|mediatype",
        },
        headers={"User-Agent": "AstroTobbyFootageSmoke/1.0 (https://astrotobby.site; licensed video verification)"},
        timeout=(5, 20),
    )
    response.raise_for_status()
    pages = ((response.json().get("query") or {}).get("pages") or {})
    candidates = []
    allowed_extensions = {".webm", ".ogv", ".ogg", ".ogx", ".mpeg", ".mpg"}
    for page in pages.values():
        title = str(page.get("title") or "")
        if Path(title).suffix.lower() not in allowed_extensions:
            continue
        info = (page.get("imageinfo") or [{}])[0]
        if not str(info.get("mime") or "").lower().startswith("video/"):
            continue
        try:
            size = int(info.get("size") or 0)
            width, height = int(info.get("width") or 0), int(info.get("height") or 0)
        except (TypeError, ValueError):
            continue
        if (size and size > MAX_DOWNLOAD_BYTES) or width < 640 or height < 360:
            continue
        license_name = str(((info.get("extmetadata") or {}).get("LicenseShortName") or {}).get("value") or "")
        normalized = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", license_name)).strip().lower()
        allowed = (
            "public domain" in normalized
            or normalized in {"pd", "pdm"}
            or "cc0" in normalized
            or ("cc by" in normalized and not any(term in normalized for term in ("nc", "nd", "sa")))
        )
        if not allowed or not info.get("url"):
            continue
        candidates.append({
            "id": f"wikimedia-commons-video:{page.get('pageid')}",
            "provider": "Wikimedia Commons Video",
            "url": info["url"],
        })
    print(f"Wikimedia Commons: {len(candidates)} eligible licensed video candidate(s).")
    return candidates


def _try_provider(label: str, candidates: list[dict]) -> bool:
    for candidate in candidates[:3]:
        try:
            _download_and_verify(candidate)
            return True
        except Exception as exc:
            print(f"{label} candidate {candidate.get('id', 'unknown')} failed verification: {type(exc).__name__}: {str(exc)[:160]}")
    return False


def main() -> int:
    pexels_key = _stock_api_key("PEXELS_API_KEY", "PEXELS_API")
    pixabay_key = _stock_api_key("PIXABAY_API_KEY", "PIXABAY_API")
    print(f"Pexels API key: {'configured' if pexels_key else 'unset'}")
    print(f"Pixabay API key: {'configured' if pixabay_key else 'unset'}")

    coverr_accounts = [
        ("account-1", os.environ.get("COVERR_API_KEY", "").strip()),
        ("account-2", (os.environ.get("COVERR_API_KEY_2") or os.environ.get("COVERR_API_KEY2") or "").strip()),
    ]
    coverr_accounts = [(label, key) for label, key in coverr_accounts if key]

    providers = [
        ("Pexels", lambda: _pexels_candidates(pexels_key)),
        ("Pixabay", lambda: _pixabay_candidates(pixabay_key)),
        ("Coverr", lambda: _coverr_candidates(coverr_accounts)),
        ("Wikimedia Commons", _commons_candidates),
    ]
    failures = []
    for label, search in providers:
        try:
            candidates = search()
            if _try_provider(label, candidates):
                print(f"FOOTAGE_PROVIDER_READY={label}")
                return 0
        except Exception as exc:
            failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:180]}")
            print(f"{label}: provider search failed; continuing to next source ({type(exc).__name__}).")

    summary = "; ".join(failures) or "all providers returned no verifiable moving video"
    raise SystemExit("No configured real-footage provider passed search, download, decode and motion verification. " + summary)


if __name__ == "__main__":
    raise SystemExit(main())
