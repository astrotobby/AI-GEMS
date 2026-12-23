#!/usr/bin/env python3
"""Verify both Coverr accounts and download one free, real MP4 clip."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
import requests

API_URL = "https://api.coverr.co/videos"


def _search_account(label: str, api_key: str):
    # Probe concise, representative B-roll searches before the unfiltered
    # popular feed. This validates the same query path used by production.
    queries = ("developer laptop", "laptop", "office work", "computer", "technology")
    best = None
    for query in queries:
        response = requests.get(
            API_URL,
            headers={"x-api-key": api_key},
            params={
                "query": query,
                "page": 0,
                "page_size": 5,
                "filter": "is_premium:false,is_ai_generated:false",
                "sort": "popular",
                "urls": "true",
            },
            timeout=(5, 20),
        )
        if response.status_code != 200:
            detail = str(getattr(response, "text", "") or "").replace(api_key, "[REDACTED]").strip()
            raise RuntimeError(
                f"Coverr {label} API search failed (HTTP {response.status_code}): {detail[:220]}"
            )
        try:
            hits = response.json().get("hits") or []
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Coverr {label} returned malformed search JSON.") from exc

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
        print(f"Coverr {label}: query {query!r} returned {len(eligible)} eligible free MP4 candidate(s).")
        if eligible:
            # One real MP4 is enough for this health check. Production performs
            # its own topic-specific searches; do not spend the demo quota here.
            print(f"Coverr {label}: verified a searchable B-roll term ({query!r}).")
            return eligible[0]

    # Preserve the authentication/download smoke check even if searched terms
    # have no match; production still fails closed on visual relevance.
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
        detail = str(getattr(response, "text", "") or "").replace(api_key, "[REDACTED]").strip()
        raise RuntimeError(
            f"Coverr {label} API listing failed (HTTP {response.status_code}): {detail[:220]}"
        )
    try:
        hits = response.json().get("hits") or []
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Coverr {label} returned malformed listing JSON.") from exc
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
    print(f"Coverr {label}: unfiltered listing returned {len(eligible)} eligible free MP4 candidate(s), but no tested B-roll term matched.")
    return eligible[0]

def _verify_download(item, video_url) -> None:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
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

        # The imageio-ffmpeg wheel provides a pinned FFmpeg binary. This avoids
        # apt-get update on a disposable runner and removes the smoke test's
        # dependency on a system ffprobe installation.
        probe = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(video_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        metadata = probe.stderr or ""
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", metadata)
        if "Video:" not in metadata or not match:
            raise RuntimeError("Coverr MP4 did not contain a readable video stream and duration.")
        hours, minutes, seconds = match.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        if duration < 0.25:
            raise RuntimeError(f"Coverr MP4 duration was invalid ({duration:.2f}s).")

        # Decode a real frame, so metadata alone cannot make a corrupt file pass.
        decode = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(video_path), "-frames:v", "1", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if decode.returncode != 0:
            raise RuntimeError("Coverr MP4 could not decode its first video frame.")
    print(f"Coverr MP4 download and FFmpeg decode passed ({duration:.1f}s; item {item.get('id', 'id unavailable')}).")


def main() -> int:
    accounts = [
        ("account-1", os.environ.get("COVERR_API_KEY", "").strip()),
        ("account-2", (os.environ.get("COVERR_API_KEY_2") or os.environ.get("COVERR_API_KEY2") or "").strip()),
    ]
    configured = [(label, key) for label, key in accounts if key]
    if not configured:
        raise SystemExit("No Coverr API credentials configured; add at least one Coverr account secret.")

    # Account 2 is an optional capacity/failover addition. One healthy account
    # must keep production available even when the optional key is absent,
    # expired, or rate-limited.
    verified = []
    failures = []
    for label, key in configured:
        try:
            verified.append((label, key, *_search_account(label, key)))
        except Exception as exc:
            # Do not print response bodies or secret values.
            message = f"{label}: {type(exc).__name__}: {str(exc)[:220]}"
            failures.append(message)
            print(f"WARNING: Coverr {message}; continuing with any other configured account.")

    if not verified:
        raise SystemExit("No configured Coverr account passed authentication and free-video search. " + "; ".join(failures))

    # Download from the first healthy account, then fail over to the other
    # verified account if its returned MP4 URL is unavailable or corrupt.
    download_source = None
    download_failures = []
    for label, _key, item, video_url in verified:
        try:
            _verify_download(item, video_url)
            download_source = label
            break
        except Exception as exc:
            download_failures.append(f"{label}: {type(exc).__name__}: {str(exc)[:220]}")
            print(f"WARNING: Coverr MP4 from {label} failed verification; trying the next healthy account.")

    if not download_source:
        raise SystemExit("No healthy Coverr account produced a decodable MP4. " + "; ".join(download_failures))

    healthy = ", ".join(label for label, *_rest in verified)
    print(f"Coverr ready: healthy account(s): {healthy}; verified MP4 source: {download_source}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
