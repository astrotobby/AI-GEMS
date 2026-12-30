#!/usr/bin/env python3
"""Keep the long-form recovery dispatcher alive without an external PC cron.

Each recovery run can schedule the next tick with GITHUB_TOKEN workflow_dispatch.
GitHub scheduled workflows remain the backstop if that chain dies. Duplicate
chains are refused when another recovery run is already queued or in progress.
This script never dispatches the long-form render workflow.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone


REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
RECOVERY_WORKFLOW_FILE = os.environ.get(
    "LONGFORM_RECOVERY_WORKFLOW_FILE", "longform-scheduler-recovery.yml"
)
DEFAULT_BRANCH = "main"
API_ROOT = "https://api.github.com"
HEARTBEAT_SLEEP_SECONDS = int(os.environ.get("RECOVERY_HEARTBEAT_SLEEP_SECONDS", "900"))
CHAIN_STALE_AFTER = timedelta(minutes=25)
ACTIVE_STATUSES = {"queued", "in_progress", "waiting", "requested", "pending"}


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
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"GitHub API {method} failed with HTTP {exc.code}: {detail}") from None
    except Exception as exc:
        raise RuntimeError(f"GitHub API {method} failed: {type(exc).__name__}") from exc


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def other_active_recovery_runs(runs: list[dict], current_run_id: str | int | None) -> list[dict]:
    current = str(current_run_id or "")
    active = []
    for run in runs:
        if str(run.get("id") or "") == current:
            continue
        if str(run.get("status") or "") in ACTIVE_STATUSES:
            active.append(run)
    return active


def latest_completed_recovery_run(runs: list[dict], current_run_id: str | int | None = None) -> dict | None:
    current = str(current_run_id or "")
    completed = []
    for run in runs:
        if str(run.get("id") or "") == current:
            continue
        if str(run.get("status") or "") != "completed":
            continue
        stamped = parse_timestamp(run.get("updated_at") or run.get("run_started_at") or run.get("created_at"))
        if stamped is None:
            continue
        completed.append((stamped, run))
    if not completed:
        return None
    completed.sort(key=lambda item: item[0], reverse=True)
    return completed[0][1]


def chain_is_stale(
    runs: list[dict],
    now: datetime | None = None,
    current_run_id: str | int | None = None,
    stale_after: timedelta = CHAIN_STALE_AFTER,
) -> bool:
    """True when no recovery run is active and the last tick is older than the backstop window."""
    if other_active_recovery_runs(runs, current_run_id):
        return False
    current_active = any(
        str(run.get("id") or "") == str(current_run_id or "")
        and str(run.get("status") or "") in ACTIVE_STATUSES
        for run in runs
    )
    if current_active:
        return False
    latest = latest_completed_recovery_run(runs, current_run_id)
    if latest is None:
        return True
    stamped = parse_timestamp(latest.get("updated_at") or latest.get("created_at"))
    if stamped is None:
        return True
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return current - stamped >= stale_after


def next_tick_decision(
    runs: list[dict],
    current_run_id: str | int | None,
) -> dict:
    """Dispatch the next heartbeat only when this run is the sole active chain."""
    others = other_active_recovery_runs(runs, current_run_id)
    if others:
        ids = ", ".join(str(run.get("id")) for run in others[:5])
        return {
            "dispatch": False,
            "reason": (
                "another recovery run is already queued or in progress "
                f"({ids}); refusing to start a duplicate heartbeat chain"
            ),
        }
    return {
        "dispatch": True,
        "reason": "no successor recovery run is active; scheduling the next GitHub-native heartbeat",
    }


def list_recovery_runs(token: str) -> list[dict]:
    path = (
        f"/repos/{REPOSITORY}/actions/workflows/{RECOVERY_WORKFLOW_FILE}/runs"
        "?per_page=30"
    )
    response = api_request("GET", path, token) or {}
    runs = response.get("workflow_runs") or []
    return runs if isinstance(runs, list) else []


def dispatch_next_heartbeat(token: str) -> None:
    path = f"/repos/{REPOSITORY}/actions/workflows/{RECOVERY_WORKFLOW_FILE}/dispatches"
    api_request(
        "POST",
        path,
        token,
        {
            "ref": DEFAULT_BRANCH,
            "inputs": {"heartbeat": "true"},
        },
    )


def write_summary(message: str) -> None:
    print(message)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(f"## Long-form recovery heartbeat\n\n{message}\n")


def main(sleep_seconds: int | None = None) -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GH_TOKEN is required to schedule the recovery heartbeat")

    current_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    delay = HEARTBEAT_SLEEP_SECONDS if sleep_seconds is None else int(sleep_seconds)

    runs = list_recovery_runs(token)
    decision = next_tick_decision(runs, current_run_id)
    if not decision["dispatch"]:
        write_summary(decision["reason"])
        return 0

    if delay > 0:
        write_summary(
            f"Waiting {delay} seconds before the next recovery tick so GitHub cron, "
            "workflow_run, and optional owner dispatches can land without a tight loop."
        )
        time.sleep(delay)
        runs = list_recovery_runs(token)
        decision = next_tick_decision(runs, current_run_id)
        if not decision["dispatch"]:
            write_summary(decision["reason"])
            return 0

    dispatch_next_heartbeat(token)
    write_summary(
        "Dispatched the next long-form scheduler recovery heartbeat via workflow_dispatch. "
        "GitHub cron remains the backstop if this chain stops."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        write_summary(f"Heartbeat scheduling failed: {type(exc).__name__}: {str(exc)[:500]}")
        raise SystemExit(1)
