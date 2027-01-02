#!/usr/bin/env python3
"""Skip YouTube ledger verification while a long-form writer currently holds state."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
API_ROOT = "https://api.github.com"
WRITER_WORKFLOWS = (
    "longform-youtube.yml",
    "repair-duplicate-longform-visuals.yml",
    "reconcile-existing-longform-upload.yml",
)
ACTIVE_WRITER_STATUSES = {"in_progress"}


def api_request(path: str, token: str) -> dict:
    request = urllib.request.Request(
        API_ROOT + path,
        method="GET",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"GitHub API GET failed with HTTP {exc.code}: {detail}") from None
    except Exception as exc:
        raise RuntimeError(f"GitHub API GET failed: {type(exc).__name__}") from exc


def writer_runs_in_progress(token: str, fetch=api_request) -> list[dict]:
    busy: list[dict] = []
    for workflow in WRITER_WORKFLOWS:
        payload = fetch(
            f"/repos/{REPOSITORY}/actions/workflows/{workflow}/runs?status=in_progress&per_page=20",
            token,
        ) or {}
        for run in payload.get("workflow_runs") or []:
            if run.get("status") in ACTIVE_WRITER_STATUSES:
                busy.append(
                    {
                        "workflow": workflow,
                        "id": run.get("id"),
                        "status": run.get("status"),
                    }
                )
    return busy


def write_output(busy: bool) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    value = "true" if busy else "false"
    print(f"longform_writer_busy={value}")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(f"busy={value}\n")


def main() -> int:
    token = os.environ.get("GH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GH_TOKEN is required to check long-form writer activity")
    busy_runs = writer_runs_in_progress(token)
    if busy_runs:
        details = ", ".join(f"{row['workflow']}#{row['id']}" for row in busy_runs)
        print(f"Deferring YouTube publication verification; active writer(s): {details}")
        write_output(True)
        return 0
    write_output(False)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Verification deferral check failed closed: {type(exc).__name__}: {exc}")
        raise SystemExit(1)
