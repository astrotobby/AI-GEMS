#!/usr/bin/env python3
"""Fail closed before long-form MuseTalk dispatch while a Kaggle GPU lock remains."""
from __future__ import annotations

from kaggle_gpu_quarantine import (
    ensure_state_file,
    quarantine_block_reason,
)
from reconcile_longform_schedule import kaggle_quota_block_reason, read_ledger


def main() -> int:
    ensure_state_file()
    gpu_reason = quarantine_block_reason()
    if gpu_reason:
        print(f"BLOCKED: {gpu_reason}")
        return 1

    ledger = read_ledger()
    quota_reason = kaggle_quota_block_reason(ledger)
    if quota_reason:
        print(f"BLOCKED: {quota_reason}")
        return 1

    print(
        "MuseTalk quota guard clear: no active Kaggle GPU quarantine, "
        "weekly-quota lock, or stale owner-confirmed reset."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
