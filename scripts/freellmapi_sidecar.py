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
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        suffix = f": {sanitize(detail)[:300]}" if detail else ""
        raise RuntimeError(f"FreeLLMAPI returned HTTP {exc.code} for {path}{suffix}") from None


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


def ready_model_ids(model_list: dict) -> list[str]:
    """Select only models the router says can serve a request right now."""
    candidates = []
    for row in model_list.get("data") or []:
        if not isinstance(row, dict) or row.get("available") is not True:
            continue
        if row.get("execution_status") not in (None, "ready"):
            continue
        model_id = str(row.get("id") or "").strip()
        if not model_id or model_id.casefold() in {"auto", "fusion"}:
            continue
        if model_id.casefold().startswith("auto:"):
            continue
        try:
            context = int(row.get("context_length") or row.get("context_window") or 0)
        except (TypeError, ValueError):
            context = 0
        owned_by = str(row.get("owned_by") or "").casefold()
        candidates.append(
            {
                "id": model_id,
                "context": context,
                # Prefer a route that will not spend the output budget on
                # reasoning, while retaining the platform for smoke-test
                # diversification.
                "reasoning": "reasoning" in model_id.casefold(),
                "platform": owned_by or "unknown",
            }
        )
    candidates.sort(
        key=lambda row: (
            row["platform"] != "ovh",
            row["reasoning"],
            -row["context"],
            row["id"].casefold(),
        )
    )
    # Round-robin providers instead of spending every smoke attempt on OVH
    # when its anonymous quota is exhausted.  OVH remains first when present.
    groups = {}
    for row in candidates:
        groups.setdefault(row["platform"], []).append(row)
    platform_order = sorted(groups, key=lambda platform: (platform != "ovh", platform))
    ordered = []
    while groups:
        for platform in platform_order:
            if platform not in groups:
                continue
            ordered.append(groups[platform].pop(0)["id"])
            if not groups[platform]:
                del groups[platform]
    return ordered


def smoke_chat(api_key: str, model_id: str) -> str:
    """Prove that an explicit model returns visible text before using it."""
    payload = request_json(
        "/v1/chat/completions",
        method="POST",
        payload={
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with exactly OK"}],
            "max_tokens": 32,
        },
        bearer=api_key,
        timeout=75,
    )
    choices = payload.get("choices") or []
    choice = choices[0] if choices else {}
    content = (choice.get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in ("text", None)
        )
    output = str(content or "").strip()
    if not output:
        raise RuntimeError(f"FreeLLMAPI model {model_id} returned an empty smoke completion")
    return output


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

        # Do not hand the model an API key unless the fresh catalog contains a
        # model that is actually available.  The unfiltered catalog also lists
        # disabled/no-key rows and is not a readiness signal.
        models_deadline = time.monotonic() + 60
        model_ids = []
        while time.monotonic() < models_deadline:
            try:
                model_list = request_json("/v1/models?available=true", bearer=api_key, timeout=20)
                model_ids = ready_model_ids(model_list)
                if len(model_ids) >= MODEL_COUNT_REQUIRED:
                    break
            except Exception:
                pass
            time.sleep(5)
        if len(model_ids) < MODEL_COUNT_REQUIRED:
            raise RuntimeError(
                f"FreeLLMAPI exposed {len(model_ids)} ready models after 60s; skipping optional sidecar"
            )

        # A catalog row is not proof of inference.  Try a small, bounded set of
        # explicit routes and export only one that returned visible text.
        selected_model = None
        smoke_errors = []
        for model_id in model_ids[:4]:
            try:
                smoke_chat(api_key, model_id)
                selected_model = model_id
                break
            except Exception as exc:
                smoke_errors.append(f"{model_id}: {sanitize(exc)[:220]}")
        if not selected_model:
            raise RuntimeError(
                "No ready FreeLLMAPI chat route responded; " + "; ".join(smoke_errors)
            )

        fallback_models = [selected_model] + [
            model_id for model_id in model_ids if model_id != selected_model
        ]
        fallback_models = fallback_models[:4]
        print(f"::add-mask::{api_key}")
        with open(github_env, "a", encoding="utf-8") as stream:
            stream.write(f"FREELLMAPI_API_KEY={api_key}\n")
            stream.write(f"FREELLMAPI_BASE_URL={BASE_URL}/v1\n")
            stream.write(f"FREELLMAPI_MODEL={selected_model}\n")
            stream.write("FREELLMAPI_FALLBACK_MODELS=" + ",".join(fallback_models) + "\n")

        # The database and generated client key remain only inside the
        # disposable container until the always() cleanup step.
        print(
            "::notice::FreeLLMAPI ready for this dry-run: "
            f"{len(model_ids)} ready models visible; explicit route {selected_model} passed a chat smoke test; "
            "OVH and AI Horde anonymous routes only; Kilo disabled."
        )
        return True
    except Exception as exc:
        detail = sanitize(exc)[:500]
        # Report the actionable error first; GitHub can retain only a bounded
        # number of annotations from this step.
        print(
            "::warning::FreeLLMAPI sidecar unavailable; existing Gemini/OpenCode/"
            f"Anthropic fallbacks remain active ({type(exc).__name__}: {detail or 'no error detail'})."
        )
        for line in container_logs():
            print(f"::warning::FreeLLMAPI container log: {line}")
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
