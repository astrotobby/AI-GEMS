#!/usr/bin/env python3
"""Recover missed next-day long-form YouTube slots without duplicating uploads.

This runs as a lightweight hourly GitHub Actions heartbeat. It checks the
committed production ledger and the main publishing workflow's active runs,
then dispatches at most one missing slot. The publishing workflow remains the
single writer for uploads and the shared visual-history registry.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from kaggle_gpu_quarantine import quarantine_block_reason as kaggle_gpu_quarantine_block_reason

REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
MAIN_WORKFLOW_ID = os.environ.get("LONGFORM_WORKFLOW_ID", "422299065")
DEFAULT_BRANCH = "main"
API_ROOT = "https://api.github.com"
LEDGER_PATH = Path(
    os.environ.get("LONGFORM_LEDGER_PATH", "whop-clipper/state/longform/ledger.json")
)
EAT = ZoneInfo("Africa/Nairobi")
STALE_JOB_AFTER = timedelta(hours=3)
MIN_SLOT_LEAD_TIME = timedelta(hours=2)
SLOTS = (
    ("astrotobby", "06:00"),
    ("digital_nomad", "07:40"),
    ("astrotobby", "09:20"),
    ("digital_nomad", "11:00"),
    ("astrotobby", "12:40"),
    ("digital_nomad", "14:20"),
    ("astrotobby", "16:00"),
    ("digital_nomad", "17:40"),
    ("astrotobby", "19:20"),
    ("digital_nomad", "21:00"),
)
DONE_STATUSES = {"scheduled", "published"}
IN_PROGRESS_STATUSES = {"scripted", "rendering", "rendered", "validated"}
UPLOAD_EVIDENCE_FIELDS = (
    "upload_started_at",
    "upload_response_received_at",
    "video_id",
    "url",
    "scheduled_at",
    "published_verified_at",
)
KAGGLE_QUOTA_FAILURE_MARKERS = (
    "maximum weekly gpu quota",
    "weekly gpu quota",
    "gpu quota of",
)


def job_id(target_date: date, channel: str, slot: str) -> str:
    return f"{target_date:%Y%m%d}_{channel}_{slot.replace(':', '')}"


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=EAT)
    return parsed.astimezone(EAT)



def job_has_upload_evidence(job: dict) -> bool:
    """Treat any upload marker as ambiguous, even if a later run marked it failed."""
    status = str(job.get("status") or "").strip().lower()
    return status == "uploading" or any(job.get(field) for field in UPLOAD_EVIDENCE_FIELDS)


def latest_kaggle_quota_failure(jobs: dict) -> tuple[datetime | None, str] | None:
    """Return the latest recorded Kaggle weekly GPU quota failure, if any."""
    failures = []
    for key, job in jobs.items():
        failure = job.get("failure") or {}
        message = str(failure.get("message") or "").casefold()
        if not any(marker in message for marker in KAGGLE_QUOTA_FAILURE_MARKERS):
            continue
        failed_at = parse_timestamp(
            failure.get("failed_at") or job.get("updated_at") or job.get("created_at")
        )
        failures.append((failed_at, str(key)))
    if not failures:
        return None
    return max(
        failures,
        key=lambda item: item[0] or datetime.min.replace(tzinfo=EAT),
    )


def has_successful_render_after(jobs: dict, failed_at: datetime | None) -> bool:
    """Only a later completed render proves that free MuseTalk GPU capacity returned."""
    if failed_at is None:
        return False
    for job in jobs.values():
        rendered_at = parse_timestamp(job.get("rendered_at"))
        if rendered_at and rendered_at > failed_at:
            return True
    return False


def kaggle_quota_block_reason(
    ledger: dict,
    confirmed_reset_at: str | None = None,
) -> str | None:
    """Fail closed after a weekly-quota rejection until reset is owner-confirmed.

    The confirmation is an Actions repository variable containing an ISO-8601
    timestamp observed after Kaggle's quota reset. An old confirmation cannot
    release a newer quota-failure quarantine.
    """
    jobs = ledger.get("jobs") or {}
    failure = latest_kaggle_quota_failure(jobs)
    if not failure:
        return None

    failed_at, failed_job_id = failure
    if has_successful_render_after(jobs, failed_at):
        return None

    # A legacy single-account quota failure is not a pool-wide outage. The
    # current renderer can quarantine that account and retry the remaining
    # independently authorized Kaggle profiles. Lock the scheduler only when
    # the latest batch explicitly reports that every configured profile failed.
    failed_job = jobs.get(failed_job_id) or {}
    failure_message = str((failed_job.get("failure") or {}).get("message") or "").casefold()
    if "all configured kaggle credential slots failed" not in failure_message:
        return None

    confirmation_value = (
        confirmed_reset_at
        if confirmed_reset_at is not None
        else os.environ.get("MUSE_TALK_GPU_QUOTA_RESET_AT", "")
    )
    confirmed_at = parse_timestamp(confirmation_value)
    if failed_at and confirmed_at and confirmed_at > failed_at:
        return None

    return (
        f"Kaggle weekly GPU quota exhaustion was recorded for {failed_job_id}; "
        "no later successful MuseTalk render or newer owner-confirmed quota-reset timestamp "
        "has been recorded. Verify available free GPU quota in Kaggle, then set the AI-GEMS "
        "Actions repository variable MUSE_TALK_GPU_QUOTA_RESET_AT to the observed reset "
        "time in ISO-8601 format before allowing another MuseTalk dispatch."
    )


def read_ledger(path: Path = LEDGER_PATH) -> dict:
    if not path.exists():
        raise RuntimeError("Long-form ledger is missing; refusing automatic dispatch")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Long-form ledger cannot be read safely: {type(exc).__name__}") from exc
    if not isinstance(data, dict) or "jobs" not in data or not isinstance(data["jobs"], dict):
        raise RuntimeError("Long-form ledger has an invalid structure; refusing automatic dispatch")
    return data


def select_next_slot(
    ledger: dict,
    target_date: date,
    now: datetime | None = None,
) -> dict:
    """Return the first safe slot on one date, skipping slots too close to publish time."""
    current = (now or datetime.now(EAT)).astimezone(EAT)
    jobs = ledger.get("jobs") or {}
    blocked_slots: list[dict] = []

    gpu_quarantine_reason = kaggle_gpu_quarantine_block_reason(now=current)
    if gpu_quarantine_reason:
        return {
            "action": "blocked",
            "blocked_slots": [],
            "reason": f"automatic dispatch paused: {gpu_quarantine_reason}",
        }
    quota_block_reason = kaggle_quota_block_reason(ledger)
    quota_blocked = quota_block_reason is not None

    for channel, slot in SLOTS:
        key = job_id(target_date, channel, slot)
        job = jobs.get(key) or {}
        status = str(job.get("status") or "").strip().lower()

        if status in DONE_STATUSES:
            continue

        # Any upload marker is authoritative, even if a later error handler
        # changed the job status to "failed". Never auto-retry an ambiguous upload.
        if job_has_upload_evidence(job):
            blocked_slots.append({
                "channel": channel,
                "slot": slot,
                "job_id": key,
                "reason": "ambiguous upload evidence exists; inspect the YouTube video before retrying this slot",
            })
            continue

        # A recent non-terminal ledger record may belong to a still-running job.
        # Wait rather than start another render for the same channel slot.
        if status in IN_PROGRESS_STATUSES:
            updated = parse_timestamp(job.get("updated_at") or job.get("created_at"))
            if updated is None or current - updated < STALE_JOB_AFTER:
                return {
                    "action": "wait",
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "target_date": target_date.isoformat(),
                    "reason": f"ledger status is {status}; waiting for the active render window",
                    "blocked_slots": blocked_slots,
                }

        # Recover today's missed slots only while there is still a safe window
        # for research, rendering, upload processing, and scheduled publication.
        # Slots within two hours of publish time are skipped, not published late.
        publish_at = datetime.fromisoformat(
            f"{target_date.isoformat()}T{slot}"
        ).replace(tzinfo=EAT)
        if publish_at <= current + MIN_SLOT_LEAD_TIME:
            continue

        # A weekly quota failure is an external capacity block, not a code retry.
        if quota_blocked:
            blocked_slots.append({
                "channel": channel,
                "slot": slot,
                "job_id": key,
                "reason": quota_block_reason,
            })
            return {
                "action": "blocked",
                "blocked_slots": blocked_slots,
                "reason": f"automatic dispatch paused: {quota_block_reason}",
            }

        return {
            "action": "dispatch",
            "channel": channel,
            "slot": slot,
            "job_id": key,
            "target_date": target_date.isoformat(),
            "blocked_slots": blocked_slots,
        }

    if blocked_slots:
        return {
            "action": "blocked",
            "blocked_slots": blocked_slots,
            "reason": "all remaining dispatchable slots are ambiguous uploads (upload evidence present) and were not retried",
        }
    return {
        "action": "complete",
        "blocked_slots": [],
        "reason": "all slots are complete or too close to their publication time to render safely",
    }


def select_recovery_slot(
    ledger: dict,
    now: datetime | None = None,
) -> dict:
    """Prefer safe unfilled slots today, then tomorrow; never retry ambiguous uploads."""
    current = (now or datetime.now(EAT)).astimezone(EAT)
    deferred_ambiguous: list[dict] = []

    for target_date in (current.date(), current.date() + timedelta(days=1)):
        decision = select_next_slot(ledger, target_date, current)

        if decision["action"] == "complete":
            continue

        # An ambiguous upload on an older/current date must stay quarantined,
        # but it must not prevent a safe next-day slot from being produced.
        if decision["action"] == "blocked" and decision.get("blocked_slots"):
            deferred_ambiguous.extend(decision["blocked_slots"])
            continue

        if deferred_ambiguous:
            decision["blocked_slots"] = deferred_ambiguous + decision.get("blocked_slots", [])
        return decision

    if deferred_ambiguous:
        return {
            "action": "blocked",
            "blocked_slots": deferred_ambiguous,
            "reason": "ambiguous uploads remain quarantined; no safe current-day or next-day slot is available",
        }

    return {
        "action": "complete",
        "reason": "all current-day and next-day slots are complete or too close to their publication time",
        "blocked_slots": [],
    }


def api_request(method: str, path: str, token: str, payload: dict | None = None) -> dict | None:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API_ROOT + path,
        data=body,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as exc:
        # Do not print request headers or tokens.
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"GitHub API {method} failed with HTTP {exc.code}: {detail}") from None
    except Exception as exc:
        raise RuntimeError(f"GitHub API {method} failed: {type(exc).__name__}") from exc


def active_main_runs(token: str) -> list[dict]:
    path = f"/repos/{REPOSITORY}/actions/workflows/{MAIN_WORKFLOW_ID}/runs?per_page=100"
    response = api_request("GET", path, token) or {}
    runs = response.get("workflow_runs") or []
    active_statuses = {"queued", "in_progress", "waiting", "requested", "pending"}
    return [run for run in runs if run.get("status") in active_statuses]


def write_summary(message: str) -> None:
    print(message)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(f"## Long-form schedule recovery\n\n{message}\n")


def live_publishing_enabled(environ: dict[str, str] | None = None) -> bool:
    """The owner-controlled repository variable is the sole live-publishing switch."""
    source = os.environ if environ is None else environ
    return source.get("LONGFORM_LIVE_ENABLED", "").strip().lower() == "true"


def main() -> int:
    if not live_publishing_enabled():
        write_summary("No action: LONGFORM_LIVE_ENABLED is not true.")
        return 0

    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GH_TOKEN is required for the recovery workflow")

    active = active_main_runs(token)
    if active:
        ids = ", ".join(str(run.get("id")) for run in active[:5])
        write_summary(f"No action: main long-form workflow already has an active or queued run ({ids}).")
        return 0

    current = datetime.now(EAT)
    decision = select_recovery_slot(read_ledger(), current)

    if decision["action"] == "complete":
        write_summary(
            f"No action for {current.date()} or {current.date() + timedelta(days=1)}: "
            f"{decision['reason']}."
        )
        return 0
    if decision["action"] == "wait":
        target_date = decision["target_date"]
        write_summary(
            f"Waiting on {decision['channel']} {decision['slot']} for {target_date}: "
            f"{decision['reason']}."
        )
        return 0
    if decision["action"] == "blocked":
        target_date = decision.get("target_date") or current.date().isoformat()
        blocked = decision.get("blocked_slots") or []
        details = "; ".join(
            f"{row['channel']} {row['slot']} ({row['job_id']})" for row in blocked
        )
        suffix = f" Quarantined slot(s): {details}." if details else ""
        write_summary(
            f"Blocked automatic recovery for {target_date}: "
            f"{decision['reason'].rstrip('.')}.{suffix} No upload was retried."
        )
        return 0

    target_date = date.fromisoformat(decision["target_date"])
    dispatch_path = f"/repos/{REPOSITORY}/actions/workflows/{MAIN_WORKFLOW_ID}/dispatches"
    api_request(
        "POST",
        dispatch_path,
        token,
        {
            "ref": DEFAULT_BRANCH,
            "inputs": {
                "channel": decision["channel"],
                "slot": decision["slot"],
                "target_date": target_date.isoformat(),
                "dry_run": "false",
            },
        },
    )
    blocked = decision.get("blocked_slots") or []
    blocked_note = ""
    if blocked:
        details = "; ".join(f"{row['channel']} {row['slot']}" for row in blocked)
        blocked_note = f" Earlier ambiguous slot(s) left untouched: {details}."
    write_summary(
        f"Dispatched missing slot: {decision['channel']} at {decision['slot']} EAT "
        f"for {target_date} (job {decision['job_id']}).{blocked_note}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        write_summary(f"Recovery failed closed: {type(exc).__name__}: {str(exc)[:500]}")
        raise SystemExit(1)
