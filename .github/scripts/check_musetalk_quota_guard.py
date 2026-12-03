#!/usr/bin/env python3
"""Fail closed before long-form MuseTalk dispatch while a Kaggle quota lock remains."""
from __future__ import annotations

from reconcile_longform_schedule import kaggle_quota_block_reason, read_ledger


def main() -> int:
    ledger = read_ledger()
    reason = kaggle_quota_block_reason(ledger)
    if reason:
        print(f"BLOCKED: {reason}")
        return 1
    print("MuseTalk quota guard clear: no outstanding weekly-quota lock or a newer owner-confirmed reset is recorded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
