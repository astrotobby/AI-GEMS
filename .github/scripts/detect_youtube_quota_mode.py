#!/usr/bin/env python3
"""Select a safe YouTube upload-quota mode from the two restored OAuth client IDs.

YouTube Data API quota belongs to the Google Cloud project that owns an OAuth
client, not to the channel name. Per-channel quotas are enabled only when both
client IDs expose different, verifiable Google project numbers.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN_DIR = ROOT / "whop-clipper" / "work" / "yt_tokens"
CLIENT_ID_RE = re.compile(r"^(?P<project>\d+)-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$")


def google_project_number(client_id: str | None) -> str | None:
    """Return the project number embedded in a standard Google OAuth client ID."""
    match = CLIENT_ID_RE.fullmatch(str(client_id or "").strip())
    return match.group("project") if match else None


def read_client_id(path: Path) -> str | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    client_id = value.get("client_id") if isinstance(value, dict) else None
    return str(client_id).strip() if isinstance(client_id, str) and client_id.strip() else None


def select_quota_mode(
    astro_client_id: str | None,
    nomad_client_id: str | None,
    requested_mode: str | None = None,
) -> tuple[str, str]:
    """Never infer independent quota from channel names or different client IDs alone."""
    requested = str(requested_mode or "").strip().casefold()
    if requested == "shared":
        return "shared", "shared mode explicitly requested"
    astro_project = google_project_number(astro_client_id)
    nomad_project = google_project_number(nomad_client_id)
    if astro_project and nomad_project and astro_project != nomad_project:
        return "per_channel", "two distinct Google Cloud project numbers verified"
    if not astro_project or not nomad_project:
        return "shared", "could not verify both Google Cloud project numbers"
    return "shared", "both OAuth clients belong to the same Google Cloud project"


def detect_from_token_files(token_dir: Path | None = None, requested_mode: str | None = None) -> tuple[str, str]:
    directory = token_dir or TOKEN_DIR
    astro = read_client_id(directory / "ASTRO_TOBBY.json")
    nomad = read_client_id(directory / "DIJITOL_NOMAD.json")
    return select_quota_mode(astro, nomad, requested_mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-github-env", action="store_true",
        help="append the verified YOUTUBE_QUOTA_MODE to the GitHub Actions environment file",
    )
    args = parser.parse_args(argv)
    mode, reason = detect_from_token_files(requested_mode=os.environ.get("YOUTUBE_QUOTA_MODE"))
    print(f"YOUTUBE_QUOTA_MODE_SELECTED={mode}")
    print(f"YOUTUBE_QUOTA_MODE_REASON={reason}")
    if args.write_github_env:
        target = os.environ.get("GITHUB_ENV", "").strip()
        if not target:
            raise SystemExit("--write-github-env requires GITHUB_ENV")
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(f"YOUTUBE_QUOTA_MODE={mode}\n")
        print("YOUTUBE_QUOTA_MODE_WRITTEN_TO_GITHUB_ENV")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
