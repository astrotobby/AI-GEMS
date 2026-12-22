#!/usr/bin/env python3
"""Verify both Coverr accounts and download one free, real MP4 clip."""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import requests

API_URL = "https://api.coverr.co/videos"


def _search_account(label: str, api_key: str):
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
        raise RuntimeError(f"Coverr {label} API request failed (HTTP {response.status_code}).")

    try:
        hits = response.json().get("hits") or []
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Coverr {label} returned malformed JSON.") from exc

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
        raise RuntimeError(f"Coverr {label} returned no eligible free, non-AI MP4.")
    print(f"Coverr {label}: authenticated search returned {len(eligible)} eligible free MP4 candidate(s).")
    return eligible[0]


def _verify_download(item, video_url) -> None:
    with tempfile.TemporaryDirectory(prefix="coverr-api-smoke-") as temp_dir:
        video_path = Path(temp_dir) / "coverr-smoke.mp4"
        download = requests.get(video_url, stream=True, timeout=(5, 45))
        if download.status_code != 200:
            raise RuntimeError(f"Coverr MP4 download failed (HTTP {download.status_code}).")
        with video_path.open("wb") as output:
            for chunk in download.iter_content(chunk_size=1024 * 256):
                if chunk:
                    output.write(chunk)
        if video_path.stat().st_size < 10_000:
            raise RuntimeError("Coverr MP4 download was empty or truncated.")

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
            raise RuntimeError("Coverr MP4 did not return a valid duration.") from exc
        if duration < 0.25:
            raise RuntimeError(f"Coverr MP4 duration was invalid ({duration:.2f}s).")
    print(f"Coverr MP4 download and ffprobe passed ({duration:.1f}s; item {item.get('id', 'id unavailable')}).")


def main() -> int:
    accounts = [
        ("account-1", os.environ.get("COVERR_API_KEY", "").strip()),
        ("account-2", (os.environ.get("COVERR_API_KEY_2") or os.environ.get("COVERR_API_KEY2") or "").strip()),
    ]
    missing = [label for label, key in accounts if not key]
    if missing:
        raise SystemExit(
            "Missing Coverr secret(s): " + ", ".join(missing)
            + ". Configure COVERR_API_KEY and COVERR_API_KEY_2 in AI-GEMS."
        )

    verified = []
    for label, key in accounts:
        try:
            verified.append((label, key, *_search_account(label, key)))
        except Exception as exc:
            # Do not print response bodies or secret values.
            raise SystemExit(f"Coverr {label} verification failed: {type(exc).__name__}: {str(exc)[:220]}") from exc

    # Both accounts were authenticated independently. One representative MP4 is
    # downloaded and probed so the check does not waste both accounts' quotas.
    _verify_download(verified[0][3], verified[0][4])
    print("Both Coverr API accounts are verified and available for round-robin use.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
