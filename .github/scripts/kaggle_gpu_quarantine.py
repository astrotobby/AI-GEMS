#!/usr/bin/env python3
"""Persist a bounded cooldown after the entire Kaggle GPU pool fails to attach hardware."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_STATE_PATH = Path(
    os.environ.get(
        "KAGGLE_GPU_QUARANTINE_PATH",
        "whop-clipper/state/longform/gpu-quarantine.json",
    )
)
POOL_FAILURE_MARKER = "all configured kaggle credential slots failed"
GPU_ATTACH_FAILURE_MARKERS = (
    "did not mount an nvidia device",
    "nvidia device nodes: []",
)
STATE_SCHEMA_VERSION = 1


def as_utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def next_kaggle_weekly_reset(now: datetime | None = None) -> datetime:
    """Return the next Saturday 00:00 UTC boundary, strictly in the future."""
    current = as_utc(now)
    days_until_saturday = (5 - current.weekday()) % 7
    candidate = (current + timedelta(days=days_until_saturday)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if candidate <= current:
        candidate += timedelta(days=7)
    return candidate


def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def ensure_state_file(path: Path = DEFAULT_STATE_PATH) -> None:
    """Create an explicit clear-state file so Actions cache can persist it on first run."""
    if not path.exists():
        _write_state(
            path,
            {"schema_version": STATE_SCHEMA_VERSION, "status": "clear"},
        )


def record_pool_failure(
    log_path: Path,
    *,
    run_id: str | int | None = None,
    state_path: Path = DEFAULT_STATE_PATH,
    now: datetime | None = None,
) -> bool:
    """Record only a verified pool-wide GPU attach failure; never persist log contents."""
    try:
        log_text = log_path.read_text(encoding="utf-8", errors="replace").casefold()
    except OSError:
        print(f"No pipeline log available at {log_path}; quarantine state unchanged.")
        return False

    has_pool_failure = POOL_FAILURE_MARKER in log_text
    has_device_failure = any(marker in log_text for marker in GPU_ATTACH_FAILURE_MARKERS)
    if not (has_pool_failure and has_device_failure):
        print("No pool-wide NVIDIA device allocation failure detected; quarantine state unchanged.")
        return False

    failed_at = as_utc(now)
    retry_after = next_kaggle_weekly_reset(failed_at)
    _write_state(
        state_path,
        {
            "schema_version": STATE_SCHEMA_VERSION,
            "status": "cooldown",
            "failed_at": failed_at.isoformat().replace("+00:00", "Z"),
            "retry_after": retry_after.isoformat().replace("+00:00", "Z"),
            "reason": (
                "Kaggle did not attach an NVIDIA device after the configured credential pool "
                "was exhausted. No CPU or paid GPU fallback was used."
            ),
            "run_id": str(run_id) if run_id is not None else None,
        },
    )
    print(
        "Recorded a pool-wide Kaggle GPU cooldown until "
        f"{retry_after.isoformat().replace('+00:00', 'Z')} (UTC)."
    )
    return True


def quarantine_block_reason(
    state_path: Path = DEFAULT_STATE_PATH,
    *,
    now: datetime | None = None,
    clear_expired: bool = True,
    confirmed_reset_at: str | None = None,
) -> str | None:
    """Fail closed until an owner confirms a post-failure quota reset.

    The Saturday timestamp is only a retry boundary, not evidence that Kaggle
    has restored free GPU access. Release requires MUSE_TALK_GPU_QUOTA_RESET_AT
    (or an explicit argument in tests) to contain an observed reset time that
    is later than this quarantine's failure time and is not in the future.
    """
    if not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "Kaggle GPU quarantine state cannot be read safely; refusing another GPU dispatch."

    if not isinstance(state, dict) or state.get("schema_version") != STATE_SCHEMA_VERSION:
        return "Kaggle GPU quarantine state has an unsupported structure; refusing another GPU dispatch."

    status = str(state.get("status") or "").strip().lower()
    if status == "clear":
        return None
    if status != "cooldown":
        return "Kaggle GPU quarantine state is unknown; refusing another GPU dispatch."

    retry_text = state.get("retry_after")
    try:
        retry_after = as_utc(datetime.fromisoformat(str(retry_text).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return "Kaggle GPU quarantine has no valid retry time; refusing another GPU dispatch."

    failed_text = state.get("failed_at")
    try:
        failed_at = as_utc(datetime.fromisoformat(str(failed_text).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return "Kaggle GPU quarantine has no valid failure timestamp; refusing another GPU dispatch."

    current = as_utc(now)
    confirmation_text = (
        confirmed_reset_at
        if confirmed_reset_at is not None
        else os.environ.get("MUSE_TALK_GPU_QUOTA_RESET_AT", "")
    ).strip()
    confirmed_at = None
    if confirmation_text:
        try:
            confirmed_at = as_utc(
                datetime.fromisoformat(confirmation_text.replace("Z", "+00:00"))
            )
        except ValueError:
            confirmed_at = None

    if confirmed_at is not None and failed_at < confirmed_at <= current:
        if clear_expired:
            state["status"] = "clear"
            state["cleared_at"] = current.isoformat().replace("+00:00", "Z")
            state["owner_confirmed_reset_at"] = confirmed_at.isoformat().replace("+00:00", "Z")
            _write_state(state_path, state)
        return None

    boundary = retry_after.isoformat().replace("+00:00", "Z")
    if current >= retry_after:
        return (
            "Kaggle's estimated weekly reset boundary has passed, but the pool-wide NVIDIA "
            "GPU quarantine remains active. A calendar boundary does not confirm free GPU "
            "availability. Verify quota in Kaggle and set MUSE_TALK_GPU_QUOTA_RESET_AT to "
            "the observed reset time later than the recorded failure before another dispatch."
        )

    return (
        "Kaggle's free GPU pool is quarantined after a pool-wide NVIDIA device allocation "
        f"failure until the estimated boundary {boundary} (UTC). This boundary alone does "
        "not authorize a retry; an owner-confirmed reset timestamp after the recorded "
        "failure is still required."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    record = subparsers.add_parser("record", help="record a pool-wide allocation failure from a pipeline log")
    record.add_argument("--log", required=True, type=Path)
    record.add_argument("--run-id", default=None)
    check = subparsers.add_parser("check", help="check whether a GPU pool cooldown is active")
    check.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    args = parser.parse_args(argv)

    if args.command == "record":
        record_pool_failure(
            args.log,
            run_id=args.run_id,
            state_path=DEFAULT_STATE_PATH,
        )
        return 0

    ensure_state_file(args.state)
    reason = quarantine_block_reason(args.state)
    if reason:
        print(f"BLOCKED: {reason}", file=sys.stderr)
        return 1
    print("Kaggle GPU quarantine clear; a free-GPU retry is permitted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
