#!/usr/bin/env python3
"""Record a long-form slot deferred because the daily YouTube quota cannot fit it."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from youtube_quota import defer_until_iso, slot_allowed

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "whop-clipper" / "state" / "longform" / "ledger.json"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", required=True)
    parser.add_argument("--slot", required=True)
    parser.add_argument("--target-date", required=True)
    parser.add_argument("--reason", default="")
    args = parser.parse_args()

    allowed, reason = slot_allowed("longform", args.channel, args.slot)
    if allowed and not args.reason:
        print(f"QUOTA_SLOT_ALLOWED {args.channel} {args.slot}")
        return 0

    ledger = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.is_file() else {"schema": 1, "jobs": {}}
    jobs = ledger.setdefault("jobs", {})
    job_id = f"{args.target_date.replace('-', '')}_{args.channel}_{args.slot.replace(':', '')}"
    job = jobs.get(job_id) or {
        "job_id": job_id,
        "channel": args.channel,
        "slot": args.slot,
    }
    previous_attempts = int(job.get("attempt_count") or 0)
    job.update({
        "status": "quota_deferred",
        "quota_deferred": True,
        "quota_defer_until": defer_until_iso(),
        "quota_reason": args.reason or reason,
        "attempt_count": previous_attempts,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    jobs[job_id] = job
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"QUOTA_DEFERRED {job_id}: {job['quota_reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
