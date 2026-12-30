#!/usr/bin/env python3
"""YouTube Data API quota math for the daily long-form + Shorts targets.

Default project quota is 10,000 units/day. videos.insert costs 1,600 units.
Five long-form uploads plus four Shorts therefore cost 14,400 units before
thumbnail, playlist, or verification calls, which does not fit one project.
"""
from __future__ import annotations

import os

DAILY_QUOTA_UNITS = 10_000
VIDEOS_INSERT_UNITS = 1_600
THUMBNAILS_SET_UNITS = 50
VIDEOS_LIST_UNITS = 1
LONGFORM_UPLOADS_PER_DAY = 5
SHORTS_UPLOADS_PER_DAY = 4
UPLOADS_PER_DAY = LONGFORM_UPLOADS_PER_DAY + SHORTS_UPLOADS_PER_DAY


def upload_units(count: int) -> int:
    return int(count) * VIDEOS_INSERT_UNITS


def shared_project_daily_upload_units() -> int:
    return upload_units(UPLOADS_PER_DAY)


def per_channel_daily_upload_units() -> dict[str, int]:
    # Five long-form slots are split 3 Astro Tobby + 2 DIJITOL NOMAD.
    # Each channel also publishes exactly two Shorts.
    return {
        "astrotobby": upload_units(3 + 2),
        "digital_nomad": upload_units(2 + 2),
    }


def quota_mode(environ: dict[str, str] | None = None) -> str:
    source = os.environ if environ is None else environ
    return str(source.get("YOUTUBE_QUOTA_MODE") or "").strip().casefold()


def live_upload_budget_allows_dispatch(environ: dict[str, str] | None = None) -> tuple[bool, str]:
    """Fail closed unless the owner confirms a quota layout that can fit the day."""
    mode = quota_mode(environ)
    shared = shared_project_daily_upload_units()
    if mode == "per_channel":
        per_channel = per_channel_daily_upload_units()
        overflow = {
            channel: units
            for channel, units in per_channel.items()
            if units > DAILY_QUOTA_UNITS
        }
        if overflow:
            return False, (
                "per-channel quota mode still exceeds 10,000 units: "
                + ", ".join(f"{channel}={units}" for channel, units in overflow.items())
            )
        return True, (
            "per-channel quota mode fits: "
            + ", ".join(f"{channel}={units}" for channel, units in per_channel.items())
            + f" of {DAILY_QUOTA_UNITS}"
        )
    if mode == "shared":
        return False, (
            f"shared YouTube project quota cannot fit {UPLOADS_PER_DAY} uploads/day "
            f"({shared} units > {DAILY_QUOTA_UNITS}). Use one Google Cloud project "
            "per channel and set YOUTUBE_QUOTA_MODE=per_channel, or reduce daily uploads."
        )
    return False, (
        "YOUTUBE_QUOTA_MODE is unset. Five long-form uploads plus four Shorts cost "
        f"{shared} units and exceed a single 10,000-unit project. Set the repository "
        "variable YOUTUBE_QUOTA_MODE=per_channel only after confirming each channel "
        "OAuth client belongs to its own Google Cloud project."
    )


if __name__ == "__main__":
    allowed, reason = live_upload_budget_allows_dispatch()
    print(reason)
    raise SystemExit(0 if allowed else 1)
