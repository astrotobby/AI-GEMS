#!/usr/bin/env python3
"""Verify a licensed, genuinely moving Wikimedia Commons video as a no-key fallback."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
import requests

API_URL = "https://commons.wikimedia.org/w/api.php"
MAX_BYTES = 120_000_000
MIN_MOTION_SCORE = 2.0
USER_AGENT = "AstroTobbyLongform/1.0 (https://astrotobby.site; licensed video health check)"
ALLOWED_EXTENSIONS = {".webm", ".ogv", ".ogg", ".ogx", ".mpeg", ".mpg"}


def clean_text(value: object) -> str:
    return re.sub(r"<[^>]+>", " ", str(value or "")).strip()


def license_info(metadata: dict) -> tuple[str, str] | None:
    label = clean_text((metadata.get("LicenseShortName") or {}).get("value"))
    normalized = re.sub(r"\s+", " ", label).lower()
    if "public domain" in normalized or normalized in {"pd", "pdm"}:
        return "pdm", label or "Public Domain"
    if "cc0" in normalized:
        return "cc0", label or "CC0"
    if "cc by" in normalized and not any(term in normalized for term in ("nc", "nd", "sa")):
        return "by", label
    return None


def motion_score(ffmpeg: str, file_path: Path, duration: float) -> float:
    samples = []
    expected = 96 * 54
    for fraction in (0.10, 0.30, 0.50, 0.70, 0.90):
        stamp = max(0.0, min(duration - 0.04, duration * fraction))
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{stamp:.3f}",
             "-i", str(file_path), "-frames:v", "1",
             "-vf", "scale=96:54:flags=area,format=gray", "-pix_fmt", "gray",
             "-f", "rawvideo", "pipe:1"],
            capture_output=True, timeout=30, check=False,
        )
        if result.returncode or len(result.stdout) < expected:
            raise RuntimeError("video frame decode failed during motion check")
        samples.append(result.stdout[:expected])
    differences = [
        sum(abs(a - b) for a, b in zip(left, right)) / expected
        for left, right in zip(samples, samples[1:])
    ]
    return sum(differences) / len(differences)


def probe_duration(ffmpeg: str, file_path: Path) -> float:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(file_path)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr or "")
    if "Video:" not in (result.stderr or "") or not match:
        raise RuntimeError("download is not a readable video stream")
    hours, minutes, seconds = match.groups()
    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    if duration < 1.0:
        raise RuntimeError("video is too short for a reliable motion check")
    return duration


def search_candidates(session: requests.Session, query: str) -> list[dict]:
    response = session.get(
        API_URL,
        params={
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": f"{query} filetype:video", "gsrnamespace": 6, "gsrlimit": 25,
            "prop": "imageinfo", "iiprop": "url|extmetadata|size|mime",
        },
        timeout=(5, 20),
    )
    response.raise_for_status()
    pages = ((response.json().get("query") or {}).get("pages") or {})
    candidates = []
    for page in pages.values():
        title = str(page.get("title") or "")
        if Path(title).suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        info = (page.get("imageinfo") or [{}])[0]
        if not str(info.get("mime") or "").lower().startswith("video/"):
            continue
        try:
            size = int(info.get("size") or 0)
            width, height = int(info.get("width") or 0), int(info.get("height") or 0)
        except (TypeError, ValueError):
            continue
        if size <= 0 or size > MAX_BYTES or width < 640 or height < 360:
            continue
        license_value = license_info(info.get("extmetadata") or {})
        if not license_value or not info.get("url"):
            continue
        candidates.append({
            "title": title, "url": info["url"], "size": size,
            "license": license_value[1], "source": info.get("descriptionurl") or "",
        })
    return candidates


def main() -> int:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    queries = ("data center server", "computer laboratory", "industrial machinery", "factory production", "technology research")
    seen = set()
    errors = []
    with tempfile.TemporaryDirectory(prefix="commons-video-smoke-") as tmp:
        for query in queries:
            try:
                candidates = search_candidates(session, query)
            except Exception as exc:
                errors.append(f"{query}: search {type(exc).__name__}: {str(exc)[:140]}")
                continue
            print(f"Commons video search {query!r}: {len(candidates)} licensed candidate(s).")
            for item in candidates:
                if item["url"] in seen:
                    continue
                seen.add(item["url"])
                path = Path(tmp) / f"candidate-{len(seen)}{Path(item['title']).suffix.lower()}"
                try:
                    with session.get(item["url"], stream=True, timeout=(5, 45)) as download:
                        download.raise_for_status()
                        received = 0
                        with path.open("wb") as handle:
                            for chunk in download.iter_content(chunk_size=1024 * 256):
                                if chunk:
                                    received += len(chunk)
                                    if received > MAX_BYTES:
                                        raise RuntimeError("video exceeded 120 MB safety limit")
                                    handle.write(chunk)
                    if received < 20_000:
                        raise RuntimeError("video download was empty or truncated")
                    duration = probe_duration(ffmpeg, path)
                    score = motion_score(ffmpeg, path, duration)
                    if score < MIN_MOTION_SCORE:
                        raise RuntimeError(f"insufficient visible motion ({score:.2f} < {MIN_MOTION_SCORE:.2f})")
                    print(f"Commons fallback ready: {item['title']}; {item['license']}; {duration:.1f}s; motion={score:.2f}.")
                    print(f"Source: {item['source']}")
                    return 0
                except Exception as exc:
                    errors.append(f"{item['title']}: {type(exc).__name__}: {str(exc)[:140]}")
                    path.unlink(missing_ok=True)
    print("No Commons video passed licence, download, decode and motion checks.")
    for error in errors[-8:]:
        print(f"WARNING: {error}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
