"""JSON ledger: one job per campaign clip, so each run resumes where the last stopped
and nothing is ever posted or submitted twice.

The ledger is the only dedupe record in the system, so writes are atomic:
serialise -> write `<path>.tmp` -> fsync -> os.replace. A crash mid-write can
therefore never leave a truncated ledger, and the previous good copy stays
available as `<path>.bak` and is used automatically if the main file is corrupt.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

# job lifecycle, in order
STAGES = [
    "planned",          # campaign chosen
    "sourced",          # footage downloaded
    "clipped",          # clip rendered
    "awaiting_approval",  # review mode: waiting for `approve`
    "approved",
    "published",        # live on socials
    "ready_to_submit",  # view threshold met (or none)
    "needs_livestream", # everything ready; you must livestream + submit
    "awaiting_submission",  # connector mode: the scheduled Whop-connector task submits it
    "submitted",
]
TERMINAL = {"submitted", "skipped", "failed", "needs_livestream"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = self._load()

    def _load(self) -> dict:
        """Read the ledger, falling back to the last good backup, never raising on corruption."""
        backup = self.path.with_suffix(self.path.suffix + ".bak")
        for candidate, is_backup in ((self.path, False), (backup, True)):
            if not candidate.exists():
                continue
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            data.setdefault("jobs", {})
            data.setdefault("seen", {})
            if is_backup:
                print(f"[ledger] primary ledger unreadable; recovered from {backup}", flush=True)
            return data
        return {"jobs": {}, "seen": {}}

    def save(self) -> None:
        """Write atomically so a crash cannot truncate the only dedupe record."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.data, indent=2, sort_keys=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        backup = self.path.with_suffix(self.path.suffix + ".bak")
        try:
            # Keep the previous good copy; on the very first save the payload we
            # just wrote is itself a valid backup.
            shutil.copyfile(self.path if self.path.exists() else tmp, backup)
        except OSError:
            pass
        os.replace(tmp, self.path)

    @property
    def jobs(self) -> dict[str, dict]:
        return self.data["jobs"]

    def active(self) -> list[dict]:
        return [j for j in self.jobs.values() if j["status"] not in TERMINAL]

    def for_bounty(self, bounty_id: str) -> list[dict]:
        return [j for j in self.jobs.values() if j["bounty_id"] == bounty_id]

    def add(self, bounty: dict, index: int | str, score: float) -> dict:
        jid = index if isinstance(index, str) else f"{bounty['id']}-{index}"
        job = self.jobs.setdefault(jid, {
            "id": jid, "bounty_id": bounty["id"], "title": bounty["title"], "score": score,
            "status": "planned", "created": now(), "posts": {}, "history": [],
        })
        return job

    def merge(self, other: dict) -> int:
        """Fold in a ledger written concurrently elsewhere (the Whop connector task), keeping the
        most recently updated copy of each job. Returns how many jobs came from `other`."""
        taken = 0
        for jid, theirs in other.get("jobs", {}).items():
            mine = self.jobs.get(jid)

            def stamp(job: dict) -> str:
                return str(job.get("updated") or job.get("created") or "")

            if mine is None or stamp(theirs) > stamp(mine):
                self.jobs[jid] = theirs
                taken += 1
        for k, v in other.get("seen", {}).items():
            self.data["seen"].setdefault(k, v)
        return taken

    def move(self, job: dict, status: str, **fields) -> None:
        job.update(fields)
        job["history"].append({"at": now(), "from": job["status"], "to": status})
        job["status"] = status
        job["updated"] = now()
        self.save()
