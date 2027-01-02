#!/usr/bin/env python3
"""Recover missed next-day long-form YouTube slots without duplicating uploads.

This runs as a GitHub-native heartbeat: each recovery run schedules the next
tick with workflow_dispatch, and staggered cron remains the backstop. It first
re-queues long-form runs that GitHub cancelled before any job started, then
checks the committed production ledger and the main publishing workflow's
active runs, then dispatches at most one missing slot. The publishing workflow
remains the single writer for uploads and the shared visual-history registry.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
MAIN_WORKFLOW_ID = os.environ.get("LONGFORM_WORKFLOW_ID", "422299065")
DEFAULT_BRANCH = "main"
API_ROOT = "https://api.github.com"
LEDGER_PATH = Path(
    os.environ.get("LONGFORM_LEDGER_PATH", "whop-clipper/state/longform/ledger.json")
)
EAT = ZoneInfo("Africa/Nairobi")
STALE_JOB_AFTER = timedelta(hours=3)
MIN_SLOT_LEAD_TIME = timedelta(hours=3)
AUTO_RETRY_DELAY = timedelta(minutes=30)
MAX_AUTOMATIC_ATTEMPTS = 4
# astro-blog PRs #167/#168 landed at 2026-12-29T20:31:54Z. Pre-upload jobs that
# exhausted retries against the previous renderer may take one extra recovery
# attempt after that fix; later failures stay held for manual review.
POST_FIX_RETRY_CUTOFF = datetime.fromisoformat("2026-12-29T20:31:54+00:00")
POST_FIX_RETRY_MARKERS = (
    "no sufficiently active unique real-world footage",
    "curated source-grounded repair chain",
    "expected 1,500-2,200",
)
# After this epoch, a held pre-upload slot may take one extra recovery attempt.
# Bump the timestamp in this file whenever a renderer/scheduler fix lands.
RENDERER_FIX_EPOCH = datetime.fromisoformat("2026-12-31T16:00:43+00:00")
RENDERER_FIX_EPOCH_NOT_BEFORE = datetime.fromisoformat("2026-12-29T00:00:00+00:00")
# astro-blog Gemini visual-verifier schema/fallback fix. Only failed pre-upload
# jobs carrying the exact verifier error get one bounded retry after this fix.
VISUAL_VERIFIER_FIX_EPOCH = datetime.fromisoformat("2027-01-01T17:00:00+00:00")
VISUAL_VERIFIER_FAILURE_MARKERS = (
    "gemini visual verifier returned an invalid result object",
    "all configured gemini visual-verification models failed to return a valid verdict",
)
SLOTS = (
    ("astrotobby", "10:00"),
    ("digital_nomad", "12:00"),
    ("astrotobby", "15:00"),
    ("digital_nomad", "18:00"),
    ("astrotobby", "20:00"),
)
DONE_STATUSES = {"scheduled", "published", "quality_check_private"}
IN_PROGRESS_STATUSES = {"researching", "generating_script", "scripted", "rendering", "rendered", "validated"}
UPLOAD_EVIDENCE_FIELDS = (
    "upload_started_at",
    "upload_response_received_at",
    "video_id",
    "url",
    "scheduled_at",
    "published_verified_at",
)
ACTIVE_RUN_STATUSES = {"queued", "in_progress", "waiting", "requested", "pending"}
CANCELLED_RECOVERY_LOOKBACK = timedelta(hours=36)
CONCURRENCY_DROP_WINDOW = timedelta(seconds=15)
SHARED_LOCK_WORKFLOWS = (
    "longform-youtube.yml",
    "repair-duplicate-longform-visuals.yml",
    "reconcile-existing-longform-upload.yml",
    "inspect-existing-longform-upload.yml",
    "verify-youtube-publications.yml",
)
RUN_NAME_PREFIX = "Long-form "
KNOWN_CHANNELS = {"astrotobby", "digital_nomad"}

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


def failure_matches_post_fix_retry(job: dict) -> bool:
    """Allow one extra retry only for pre-upload failures fixed on 2026-12-29."""
    failure = job.get("failure") or {}
    failed_at = parse_timestamp(failure.get("failed_at"))
    if failed_at is None or failed_at >= POST_FIX_RETRY_CUTOFF.astimezone(EAT):
        return False
    message = str(failure.get("message") or "").casefold()
    return any(marker in message for marker in POST_FIX_RETRY_MARKERS)


def failure_matches_renderer_fix_epoch(job: dict) -> bool:
    """Held pre-upload failures from before the current general renderer fix get one retry."""
    failure = job.get("failure") or {}
    failed_at = parse_timestamp(failure.get("failed_at") or job.get("updated_at"))
    if failed_at is None:
        return False
    return (
        RENDERER_FIX_EPOCH_NOT_BEFORE.astimezone(EAT)
        <= failed_at
        < RENDERER_FIX_EPOCH.astimezone(EAT)
    )


def failure_matches_visual_verifier_fix(job: dict) -> bool:
    """Retry only known pre-upload Gemini visual-verifier failures after its fix."""
    failure = job.get("failure") or {}
    failed_at = parse_timestamp(failure.get("failed_at") or job.get("updated_at"))
    if failed_at is None or failed_at >= VISUAL_VERIFIER_FIX_EPOCH.astimezone(EAT):
        return False
    message = str(failure.get("message") or "").casefold()
    return any(marker in message for marker in VISUAL_VERIFIER_FAILURE_MARKERS)


def slot_publish_at(target_date: date, slot: str) -> datetime:
    return datetime.fromisoformat(f"{target_date.isoformat()}T{slot}").replace(tzinfo=EAT)


def blocked_reason(blocked_slots: list[dict]) -> str:
    reasons = " ".join(str(row.get("reason") or "") for row in blocked_slots).casefold()
    has_ambiguous = "ambiguous" in reasons or "upload evidence" in reasons
    has_exhausted = "retries exhausted" in reasons
    has_backoff = "retry backoff" in reasons
    parts = []
    if has_ambiguous:
        parts.append("ambiguous uploads (upload evidence present)")
    if has_exhausted:
        parts.append("exhausted automatic retries")
    if has_backoff:
        parts.append("retry backoff")
    if not parts:
        parts.append("manual review")
    return "all remaining dispatchable slots are held for " + ", ".join(parts)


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
    """Return the first safe slot, using one delayed retry and holding exhausted failures."""
    current = (now or datetime.now(EAT)).astimezone(EAT)
    jobs = ledger.get("jobs") or {}
    blocked_slots: list[dict] = []

    for channel, slot in SLOTS:
        key = job_id(target_date, channel, slot)
        job = jobs.get(key) or {}
        status = str(job.get("status") or "").strip().lower()

        if status in DONE_STATUSES:
            continue

        if status == "quota_deferred":
            defer_until = parse_timestamp(job.get("quota_defer_until"))
            if defer_until is not None and current < defer_until:
                blocked_slots.append({
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "reason": f"skipped for quota until {defer_until.isoformat()}",
                })
                continue
            # After the Pacific quota reset the slot is eligible again. Treat it
            # like a missing/failed pre-upload job rather than a completed one.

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

        # Failed pre-upload jobs get one delayed automatic retry. A second
        # failure is held for manual review rather than dispatched forever.
        if status == "failed":
            attempts = max(1, int(job.get("attempt_count") or 1))
            failure = job.get("failure") or {}
            failed_at = parse_timestamp(failure.get("failed_at"))
            retry_after = parse_timestamp(failure.get("retry_after"))
            if retry_after is None and failed_at is not None:
                retry_after = failed_at + AUTO_RETRY_DELAY
            post_fix_retry = (
                attempts == MAX_AUTOMATIC_ATTEMPTS
                and (
                    failure_matches_post_fix_retry(job)
                    or failure_matches_renderer_fix_epoch(job)
                    or failure_matches_visual_verifier_fix(job)
                )
            )
            if attempts >= MAX_AUTOMATIC_ATTEMPTS and not post_fix_retry:
                blocked_slots.append({
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "reason": f"failed after {attempts} attempts; automatic retries exhausted and manual review is required",
                })
                continue
            if retry_after is None:
                blocked_slots.append({
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "reason": "failed job has no trustworthy failure timestamp; manual review is required",
                })
                continue
            if current < retry_after:
                blocked_slots.append({
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "reason": f"failed job is in retry backoff until {retry_after.isoformat()}",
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
            attempts = max(1, int(job.get("attempt_count") or 1))
            if attempts >= MAX_AUTOMATIC_ATTEMPTS:
                blocked_slots.append({
                    "channel": channel,
                    "slot": slot,
                    "job_id": key,
                    "reason": f"stale job after {attempts} attempts; automatic retries exhausted and manual review is required",
                })
                continue

        # Recover slots while there is still a safe render window. A missed
        # current-day slot may still be recovered later the same Kenya day when
        # no upload evidence exists; that recovery publishes immediately after QA.
        publish_at = slot_publish_at(target_date, slot)
        overdue = publish_at <= current
        if overdue:
            # Retry a same-day pre-upload failure, or a quota-deferred slot whose
            # Pacific reset has passed. Never start a brand-new render for a slot
            # whose publish time has passed.
            if target_date != current.date() or status not in {"failed", "quota_deferred"}:
                continue
        elif publish_at <= current + MIN_SLOT_LEAD_TIME:
            continue

        from youtube_quota import slot_allowed

        allowed, quota_reason = slot_allowed(
            "longform", channel, slot, longform=ledger, now=current
        )
        if not allowed:
            blocked_slots.append({
                "channel": channel,
                "slot": slot,
                "job_id": key,
                "reason": quota_reason,
            })
            continue

        return {
            "action": "dispatch",
            "channel": channel,
            "slot": slot,
            "job_id": key,
            "target_date": target_date.isoformat(),
            "publish_now": overdue,
            "allow_past_slot": overdue,
            "blocked_slots": blocked_slots,
        }

    if blocked_slots:
        return {
            "action": "blocked",
            "blocked_slots": blocked_slots,
            "reason": blocked_reason(blocked_slots),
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
    """Prefer safe slots today, then tomorrow; quarantine uploads and bound failed-job retries."""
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


def parse_utc_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_longform_run_name(title: str | None) -> dict[str, str] | None:
    """Recover workflow_dispatch inputs encoded in run-name/display_title."""
    text = str(title or "").strip()
    if not text.startswith(RUN_NAME_PREFIX) or " qa_package=" not in text:
        return None
    head, qa_package = text[len(RUN_NAME_PREFIX):].split(" qa_package=", 1)
    fields: dict[str, str] = {}
    for part in head.split():
        if "=" not in part:
            return None
        key, value = part.split("=", 1)
        fields[key] = value
    required = (
        "channel",
        "slot",
        "date",
        "dry_run",
        "publish_now",
        "quality_check_only",
        "repair",
        "allow_past_slot",
    )
    if any(key not in fields for key in required):
        return None
    fields["qa_package"] = qa_package or "none"
    return fields


def dispatch_inputs_from_run_name(fields: dict[str, str]) -> dict[str, str] | None:
    channel = fields.get("channel", "")
    dry_run = fields.get("dry_run", "")
    if channel not in KNOWN_CHANNELS or dry_run not in {"true", "false"}:
        return None
    slot = fields.get("slot") or ""
    if slot in {"", "auto"}:
        return None
    payload = {
        "channel": channel,
        "slot": slot,
        "dry_run": dry_run,
        "publish_now": "true" if fields.get("publish_now") == "true" else "false",
        "quality_check_only": "true" if fields.get("quality_check_only") == "true" else "false",
        "allow_past_slot": "true" if fields.get("allow_past_slot") == "true" else "false",
    }
    target_date = fields.get("date") or ""
    if target_date and target_date != "auto":
        payload["target_date"] = target_date
    repair = fields.get("repair") or "none"
    if repair not in {"", "none"}:
        payload["repair_job_ids"] = repair
    qa_package = fields.get("qa_package") or "none"
    if qa_package not in {"", "none"}:
        payload["qa_package_path"] = qa_package
    return payload


def list_workflow_runs(token: str, workflow: str, per_page: int = 100) -> list[dict]:
    path = f"/repos/{REPOSITORY}/actions/workflows/{workflow}/runs?per_page={per_page}"
    response = api_request("GET", path, token) or {}
    return list(response.get("workflow_runs") or [])


def run_job_count(token: str, run_id: int) -> int:
    path = f"/repos/{REPOSITORY}/actions/runs/{run_id}/jobs?per_page=1"
    response = api_request("GET", path, token) or {}
    return int(response.get("total_count") or 0)


def equivalent_recovery_run_exists(runs: list[dict], cancelled: dict) -> bool:
    title = str(cancelled.get("display_title") or "")
    cancelled_created = parse_utc_timestamp(cancelled.get("created_at"))
    cancelled_id = cancelled.get("id")
    if not title.startswith(RUN_NAME_PREFIX):
        return False
    for run in runs:
        if run.get("id") == cancelled_id:
            continue
        if str(run.get("display_title") or "") != title:
            continue
        if run.get("status") in ACTIVE_RUN_STATUSES:
            return True
        created = parse_utc_timestamp(run.get("created_at"))
        if (
            run.get("conclusion") == "success"
            and created is not None
            and cancelled_created is not None
            and created >= cancelled_created
        ):
            return True
    return False


def concurrency_drop_detected(cancelled: dict, group_runs: list[dict]) -> bool:
    """True when a never-started waiter disappeared as another shared-lock run arrived."""
    cancelled_at = parse_utc_timestamp(cancelled.get("updated_at") or cancelled.get("created_at"))
    cancelled_id = cancelled.get("id")
    if cancelled_at is None:
        return False
    for run in group_runs:
        if run.get("id") == cancelled_id:
            continue
        created = parse_utc_timestamp(run.get("created_at"))
        if created is None:
            continue
        delta = cancelled_at - created
        if timedelta(0) <= delta <= CONCURRENCY_DROP_WINDOW:
            return True
        # A later waiter can itself be cancelled immediately after replacing this one.
        started = parse_utc_timestamp(run.get("run_started_at") or run.get("created_at"))
        if started is None:
            continue
        if timedelta(0) <= (cancelled_at - started) <= CONCURRENCY_DROP_WINDOW:
            return True
    return False


def recover_cancelled_never_started_runs(token: str, now: datetime | None = None) -> list[str]:
    """Re-queue long-form runs that GitHub cancelled before any job started."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    longform_runs = list_workflow_runs(token, "longform-youtube.yml")
    group_runs: list[dict] = []
    for workflow in SHARED_LOCK_WORKFLOWS:
        group_runs.extend(list_workflow_runs(token, workflow, per_page=30))

    recovered: list[str] = []
    candidates = []
    for run in longform_runs:
        if run.get("conclusion") != "cancelled":
            continue
        created = parse_utc_timestamp(run.get("created_at"))
        if created is None or current - created > CANCELLED_RECOVERY_LOOKBACK:
            continue
        candidates.append(run)
    candidates.sort(key=lambda item: item.get("created_at") or "")

    dispatch_path = f"/repos/{REPOSITORY}/actions/workflows/{MAIN_WORKFLOW_ID}/dispatches"
    for run in candidates:
        run_id = int(run.get("id"))
        if run_job_count(token, run_id) != 0:
            continue
        if not concurrency_drop_detected(run, group_runs):
            continue
        if equivalent_recovery_run_exists(longform_runs, run):
            continue
        fields = parse_longform_run_name(run.get("display_title"))
        inputs = dispatch_inputs_from_run_name(fields) if fields else None
        if inputs:
            api_request(
                "POST",
                dispatch_path,
                token,
                {"ref": DEFAULT_BRANCH, "inputs": inputs},
            )
            recovered.append(
                f"re-dispatched cancelled never-started run {run_id} as "
                f"{inputs['channel']} {inputs['slot']} dry_run={inputs['dry_run']}"
            )
            longform_runs.append(
                {
                    "id": f"recovered-{run_id}",
                    "display_title": run.get("display_title"),
                    "status": "queued",
                    "created_at": current.isoformat(),
                }
            )
            continue
        api_request("POST", f"/repos/{REPOSITORY}/actions/runs/{run_id}/rerun", token)
        recovered.append(f"re-ran cancelled never-started run {run_id}")
    return recovered


def active_main_runs(token: str) -> list[dict]:
    path = f"/repos/{REPOSITORY}/actions/workflows/{MAIN_WORKFLOW_ID}/runs?per_page=100"
    response = api_request("GET", path, token) or {}
    runs = response.get("workflow_runs") or []
    return [run for run in runs if run.get("status") in ACTIVE_RUN_STATUSES]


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
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GH_TOKEN is required for the recovery workflow")

    recovered = recover_cancelled_never_started_runs(token)
    if recovered:
        write_summary("Recovered cancelled never-started long-form run(s): " + "; ".join(recovered))
    else:
        write_summary("No cancelled never-started long-form runs needed recovery.")

    if not live_publishing_enabled():
        write_summary("No action: LONGFORM_LIVE_ENABLED is not true.")
        return 0

    from youtube_quota import live_upload_budget_allows_dispatch

    allowed, quota_reason = live_upload_budget_allows_dispatch()
    write_summary(quota_reason)
    if not allowed:
        write_summary(f"No action: {quota_reason}")
        return 0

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
            f"{decision['reason'].rstrip('.')}.{suffix} No slot was retried."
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
                "publish_now": "true" if decision.get("publish_now") else "false",
                "allow_past_slot": "true" if decision.get("allow_past_slot") else "false",
            },
        },
    )
    blocked = decision.get("blocked_slots") or []
    blocked_note = ""
    if blocked:
        details = "; ".join(f"{row['channel']} {row['slot']}" for row in blocked)
        blocked_note = f" Earlier ambiguous slot(s) left untouched: {details}."
    write_summary(
        f"Scheduler recovery dispatched {decision['channel']} at {decision['slot']} EAT "
        f"for {target_date} (job {decision['job_id']}). "
        "This is not a rendered or published video; publication counts only after "
        f"YouTube Data API verification.{blocked_note}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        write_summary(f"Recovery failed closed: {type(exc).__name__}: {str(exc)[:500]}")
        raise SystemExit(1)
