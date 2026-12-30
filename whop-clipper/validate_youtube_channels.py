"""Read-only YouTube channel credential validation using AI-GEMS' token/client cache.

This script never uploads, edits, or schedules a video. Token values are never logged.
Run from the whop-clipper directory so clipper.publish can read work/yt_tokens/*.json.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from clipper import publish


OWNER_BY_CHANNEL = {
    "ASTRO_TOBBY": "goodlucktobby@gmail.com",
    "DIJITOL_NOMAD": "chanzera3@gmail.com",
}

# The scheduler uses stable internal keys; config.toml stores display names.
# Normalize both to the same canonical key before filtering, so the scheduled
# DIJITOL NOMAD run validates the correct channel instead of failing preflight.
CHANNEL_ALIASES = {
    "ASTROTOBBY": "ASTROTOBBY",
    "DIGITALNOMAD": "DIJITOLNOMAD",
    "DIJITOLNOMAD": "DIJITOLNOMAD",
}


def select_channel_targets(targets: list[dict], requested_channel: str) -> list[dict]:
    """Return only the configured target for a display name or scheduler key."""
    requested_key = publish._norm(requested_channel)
    canonical_key = CHANNEL_ALIASES.get(requested_key, requested_key)
    return [
        target
        for target in targets
        if publish._norm(target.get("channel") or "") == canonical_key
    ]


MANAGEMENT_SCOPES = {
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
}


def has_video_management_scope(scope_value: str) -> bool:
    return bool(MANAGEMENT_SCOPES.intersection(set(str(scope_value or "").split())))


def verify_video_management_scope(access_token: str) -> None:
    """Reject upload-only OAuth grants before spending time rendering a long-form video."""
    url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode(
        {"access_token": access_token}
    )
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            info = json.load(response)
    except Exception as exc:
        raise RuntimeError(
            "Google could not verify the YouTube OAuth scopes. Re-run the YouTube auth workflow "
            "for this channel and approve full YouTube account management access."
        ) from exc
    if not has_video_management_scope(info.get("scope", "")):
        raise RuntimeError(
            "YouTube OAuth token is upload-only or read-only. Long-form publishing also needs to "
            "read video status, set thumbnails, and set publishAt. Re-run Actions > YouTube auth "
            "for this channel and approve https://www.googleapis.com/auth/youtube."
        )


def channel_identity(access_token: str) -> tuple[str, str]:
    req = urllib.request.Request(
        "https://www.googleapis.com/youtube/v3/channels?part=id,snippet&mine=true",
        headers={"Authorization": "Bearer " + access_token},
    )
    with urllib.request.urlopen(req, timeout=60) as response:
        items = json.load(response).get("items") or []
    if not items:
        raise RuntimeError("channels.list(mine=true) returned no channel")
    item = items[0]
    return str(item.get("id") or ""), str((item.get("snippet") or {}).get("title") or "")


def main() -> int:
    cfg_path = Path("config.toml")
    if not cfg_path.exists():
        raise SystemExit("Run this script from the whop-clipper directory")

    import tomllib
    with cfg_path.open("rb") as handle:
        cfg = tomllib.load(handle)

    targets = [target for target in cfg.get("targets", []) if target.get("platform") == "youtube"]
    if not targets:
        raise SystemExit("No YouTube targets are configured in config.toml")

    requested_channel = os.environ.get("YOUTUBE_CHANNEL", "").strip()
    if requested_channel:
        targets = select_channel_targets(targets, requested_channel)
        if not targets:
            raise SystemExit(f"No YouTube target matches requested channel {requested_channel!r}")

    failures = 0
    report = {"ok": True, "channels": []}
    for target in targets:
        expected_title = str(target.get("channel") or "").strip()
        slug = publish._slug(target)
        owner = OWNER_BY_CHANNEL.get(slug, "owner account supplied by user")
        try:
            creds = publish._yt_working_creds(target)
            if not creds:
                raise publish.yt_not_configured(target)
            access_token = publish._yt_access_token(creds)
            verify_video_management_scope(access_token)
            channel_id, actual_title = channel_identity(access_token)
            verified_title = actual_title
            expected_id = str(target.get("channel_id") or "").strip()
            if expected_id and channel_id != expected_id:
                raise RuntimeError(
                    f"expected YouTube channel ID {expected_id!r}, authenticated channel ID is {channel_id!r}"
                )
            if not expected_id and actual_title.strip().casefold() != expected_title.casefold():
                raise RuntimeError(
                    f"expected channel {expected_title!r}, authenticated channel is {actual_title!r}"
                )
            print(
                f"VERIFIED channel={verified_title!r} channel_id={channel_id!r} "
                f"owner_account_mapping={owner!r}; YouTube video-management scope verified"
            )
            report["channels"].append({"title": expected_title, "ok": True, "error": ""})
        except Exception as exc:  # noqa: never expose the credential material
            failures += 1
            summary = str(exc)[:280]
            print(f"NOT VERIFIED channel={expected_title!r} owner_account_mapping={owner!r}: {summary}")
            report["channels"].append({"title": expected_title, "ok": False, "error": summary})

    report["ok"] = failures == 0
    status_path = Path("work") / "youtube_oauth_health.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if failures:
        print(f"Credential validation failed for {failures} YouTube channel(s). No uploads were attempted.")
        return 1
    print("Both YouTube channel credentials validated successfully. No uploads were attempted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
