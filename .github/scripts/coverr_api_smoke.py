#!/usr/bin/env python3
"""Verify Coverr Demo API credentials and download one free, real MP4 clip."""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import requests

API_URL = "https://api.coverr.co/videos"


def main() -> int:
    api_key = os.environ.get("COVERR_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("COVERR_API_KEY is missing from AI-GEMS repository secrets.")

    response = requests.get(
        API_URL,
        headers={"x-api-key": api_key},
        params={
            "page": 0,
            "page_size": 5,
            "filter": "is_premium:false,is_ai_generated:false",
            "sort": "popular",
            "urls": "true",
        },
        timeout=(5, 20),
    )
    if response.status_code != 200:
        raise SystemExit(f"Coverr API credential/preflight failed (HTTP {response.status_code}).")

    try:
        hits = response.json().get("hits") or []
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"Coverr API returned malformed JSON ({type(exc).__name__}).") from exc

    eligible = []
    for item in hits:
        if item.get("is_premium") is True or item.get("is_ai_generated") is True:
            continue
        if any(item.get(flag) for flag in ("is_sponsored", "sponsored", "sponsor")):
            continue
        urls = item.get("urls") or {}
        video_url = urls.get("mp4_download") or urls.get("mp4")
        if video_url:
            eligible.append((item, video_url))

    if not eligible:
        raise SystemExit("Coverr returned no eligible free, non-AI MP4 in its preflight results.")

    item, video_url = eligible[0]
    with tempfile.TemporaryDirectory(prefix="coverr-api-smoke-") as temp_dir:
        video_path = Path(temp_dir) / "coverr-smoke.mp4"
        download = requests.get(video_url, stream=True, timeout=(5, 45))
        if download.status_code != 200:
            raise SystemExit(f"Coverr MP4 download failed (HTTP {download.status_code}).")
        with video_path.open("wb") as output:
            for chunk in download.iter_content(chunk_size=1024 * 256):
                if chunk:
                    output.write(chunk)

        if video_path.stat().st_size < 10_000:
            raise SystemExit("Coverr MP4 download was empty or truncated.")

        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        try:
            duration = float(probe.stdout.strip())
        except ValueError as exc:
            raise SystemExit("Coverr MP4 did not return a valid duration.") from exc
        if duration < 0.25:
            raise SystemExit(f"Coverr MP4 duration was invalid ({duration:.2f}s).")

    print(
        "Coverr verified: authenticated free/non-AI search and real MP4 download "
        f"succeeded ({duration:.1f}s; item {item.get('id', 'id unavailable')})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
