#!/usr/bin/env python3
"""Start a loopback-only, disposable FreeLLMAPI router for manual dry-runs.

The service is intentionally not started for scheduled/live publishing. It uses
only anonymous OVH and AI Horde providers; Kilo is explicitly disabled because
its provider notes say prompts and outputs may be used for training.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CONTAINER = "freellmapi-longform"
IMAGE = "ghcr.io/tashfeenahmed/freellmapi:v0.16.34"
BASE_URL = "http://127.0.0.1:3001"
MODEL_COUNT_REQUIRED = 1


def docker(
    args: list[str], timeout: int = 300, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=env,
    )


def request_json(
    path: str,
    method: str = "GET",
    payload: dict | None = None,
    bearer: str | None = None,
    timeout: int = 15,
) -> dict:
    headers = {"Accept": "application/json"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(BASE_URL + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"FreeLLMAPI returned HTTP {exc.code} for {path}") from None


def sanitize(text: object) -> str:
    """Redact credentials and URLs before showing Docker/provider diagnostics."""
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text or ""))
    value = re.sub(r"https?://\S+", "[redacted-url]", value)
    value = re.sub(r"(?i)(bearer\s+)[^\s]+", r"\1[REDACTED]", value)
    value = re.sub(r"(?i)(sk-(?:cp|or-v1)-)[A-Za-z0-9_-]+", r"\1[REDACTED]", value)
    value = re.sub(
        r"(?i)([\"']?(?:api[_-]?key|token|secret|password|encryption_key|freeapi_config_json)[\"']?\s*[:=]\s*)"
        r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        r"\1[REDACTED]",
        value,
    )
    return re.sub(r"\s+", " ", value).strip()


def container_logs() -> list[str]:
    """Return sanitized recent container logs, never the container environment."""
    try:
        result = docker(["logs", "--tail", "120", CONTAINER], timeout=30)
        if result.returncode != 0:
            return []
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        return [sanitize(line)[:600] for line in output.splitlines() if line.strip()][-12:]
    except Exception:
        return []


def cleanup() -> None:
    try:
        docker(["rm", "--force", CONTAINER], timeout=30)
    except Exception:
        pass
    temp_root = os.environ.get("RUNNER_TEMP")
    if temp_root:
        shutil.rmtree(Path(temp_root) / "freellmapi-longform", ignore_errors=True)


def bootstrap() -> bool:
    if os.environ.get("FREELLMAPI_ENABLED", "true").strip().lower() not in {"1", "true", "yes"}:
        print("FreeLLMAPI sidecar disabled by configuration.")
        return False

    runner_temp = os.environ.get("RUNNER_TEMP")
    github_env = os.environ.get("GITHUB_ENV")
    if not runner_temp or not github_env:
        print("::warning::FreeLLMAPI skipped: this bootstrap is intended for GitHub Actions.")
        return False

    work_dir = Path(runner_temp) / "freellmapi-longform"
    work_dir.mkdir(parents=True, exist_ok=True)
    admin_password = secrets.token_urlsafe(36)
    admin_email = f"longform-{secrets.token_hex(6)}@example.com"
    encryption_key = secrets.token_hex(32)

    # No provider keys are injected. These are the two documented anonymous
    # chat providers. Kilo gets a disabled row so FreeLLMAPI's first-install
    # keyless auto-enable cannot turn on a provider that logs prompts/outputs
    # for training.
    config = {
        "admin": {"email": admin_email, "password": admin_password},
        "keys": [
            {"platform": "ovh", "label": "anonymous-dry-run"},
            {"platform": "aihorde", "label": "anonymous-dry-run"},
            {
                "platform": "kilo",
                "key": "disabled-by-policy",
                "label": "excluded-privacy-policy",
                "enabled": False,
            },
        ],
        "routing": {"strategy": "reliable"},
    }
    # Pass configuration through Docker's environment, not a host bind mount.
    # The image entrypoint drops to the `node` user; a runner-owned 0600 file is
    # therefore unreadable inside the container.  Inline JSON is parsed by the
    # application before its HTTP listener starts and avoids that permission
    # failure.  Docker receives the values from this process environment, so the
    # generated admin password is not placed in the command line or a log file.
    container_env = os.environ.copy()
    container_env.update(
        {
            "ENCRYPTION_KEY": encryption_key,
            "NODE_ENV": "production",
            "PORT": "3001",
            "FREEAPI_CONFIG_JSON": json.dumps(config, separators=(",", ":")),
        }
    )

    try:
        docker(["rm", "--force", CONTAINER], timeout=30)
        pulled = docker(["pull", IMAGE], timeout=420)
        if pulled.returncode != 0:
            detail = (pulled.stderr or pulled.stdout or "no Docker error output")[-400:]
            raise RuntimeError(f"pinned FreeLLMAPI container image could not be pulled: {detail}")

        started = docker(
            [
                "run",
                "--detach",
                "--name",
                CONTAINER,
                "--publish",
                "127.0.0.1:3001:3001",
                "--env",
                "ENCRYPTION_KEY",
                "--env",
                "NODE_ENV",
                "--env",
                "PORT",
                "--env",
                "FREEAPI_CONFIG_JSON",
                IMAGE,
            ],
            timeout=90,
            env=container_env,
        )
        if started.returncode != 0:
            detail = (started.stderr or started.stdout or "no Docker error output")[-400:]
            raise RuntimeError(f"FreeLLMAPI container failed to start: {detail}")

        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            try:
                request_json("/api/ping", timeout=5)
                break
            except Exception:
                time.sleep(3)
        else:
            raise RuntimeError("FreeLLMAPI health check did not become ready")

        login = request_json(
            "/api/auth/login",
            method="POST",
            payload={"email": admin_email, "password": admin_password},
        )
        session = login.get("token")
        if not session:
            raise RuntimeError("FreeLLMAPI dashboard session could not be created")

        profile = request_json(
            "/api/client-profiles",
            method="POST",
            payload={"name": "longform-dry-run"},
            bearer=session,
        )
        api_key = profile.get("key")
        if not api_key:
            raise RuntimeError("FreeLLMAPI client key could not be created")

        # Do not hand the model an API key unless this fresh catalog actually
        # contains models. It avoids routing into an empty/free catalog snapshot.
        models_deadline = time.monotonic() + 60
        model_count = 0
        while time.monotonic() < models_deadline:
            try:
                model_list = request_json("/v1/models", bearer=api_key, timeout=20)
                model_count = len(model_list.get("data") or [])
                if model_count >= MODEL_COUNT_REQUIRED:
                    break
            except Exception:
                pass
            time.sleep(5)
        if model_count < MODEL_COUNT_REQUIRED:
            raise RuntimeError(f"FreeLLMAPI catalog exposed {model_count} models after 60s; skipping optional sidecar")

        print(f"::add-mask::{api_key}")
        with open(github_env, "a", encoding="utf-8") as stream:
            stream.write(f"FREELLMAPI_API_KEY={api_key}\n")
            stream.write(f"FREELLMAPI_BASE_URL={BASE_URL}/v1\n")
            stream.write("FREELLMAPI_MODEL=auto:smart\n")

        # The database and generated client key remain only inside the
        # disposable container until the always() cleanup step.
        print(
            "::notice::FreeLLMAPI ready for this dry-run: "
            f"{model_count} catalog models visible; OVH and AI Horde anonymous routes only; Kilo disabled."
        )
        return True
    except Exception as exc:
        for line in container_logs():
            print(f"::warning::FreeLLMAPI container log: {line}")
        detail = sanitize(exc)[:500]
        print(
            "::warning::FreeLLMAPI sidecar unavailable; existing Gemini/OpenCode/"
            f"Anthropic fallbacks remain active ({type(exc).__name__}: {detail or 'no error detail'})."
        )
        try:
            docker(["rm", "--force", CONTAINER], timeout=30)
        except Exception:
            pass
        return False


if __name__ == "__main__":
    if "--cleanup" in sys.argv:
        cleanup()
    else:
        bootstrap()
