#!/usr/bin/env python3
"""Start an opt-in, loopback-only FreeLLMAPI fallback for long-form script generation.

The service starts only when FREELLMAPI_ENABLED=true. It uses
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
IMAGE = "ghcr.io/tashfeenahmed/freellmapi:v0.16.88"
BASE_URL = "http://127.0.0.1:3001"
HORDE_MODELS_URL = "https://oai.aihorde.net/v1/models"
HORDE_SENTINEL_KEY = "0000000000"
# Keep generation on the named auto:longform chain, but length repair must use
# explicit curated text models. The generic alias can resolve to a tiny model
# that undershoots the 1,500-word long-form gate.
DEFAULT_LONGFORM_REPAIR_MODELS = (
    "ovh/Mistral-Small-3.2-24B-Instruct-2506",
    "ovh/Meta-Llama-3_3-70B-Instruct",
    "ovh/gpt-oss-20b",
)


def docker(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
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
        raw = exc.read().decode("utf-8", errors="replace").strip()
        detail = raw
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                error = parsed.get("error")
                error_message = error.get("message") if isinstance(error, dict) else error
                detail = parsed.get("detail") or error_message or parsed.get("message") or raw
            else:
                detail = raw
        except (TypeError, ValueError):
            pass
        detail = " ".join(str(detail).split())
        if bearer:
            detail = detail.replace(bearer, "[REDACTED]")
        detail = re.sub(
            r"(?i)(bearer\s+|api[_-]?key[=:]\s*)[^\s,;]+",
            r"\1[REDACTED]",
            detail,
        )[:260]
        raise RuntimeError(
            f"FreeLLMAPI returned HTTP {exc.code} for {path}: {detail or 'empty error response'}"
        ) from None


def select_horde_model(catalog: dict) -> dict:
    """Choose a currently staffed text model from the live anonymous AI Horde catalogue."""
    rows = catalog.get("data") if isinstance(catalog, dict) else None
    eligible = []
    for row in rows or []:
        if not isinstance(row, dict) or not str(row.get("id") or "").strip():
            continue
        architecture = row.get("architecture") or {}
        inputs = architecture.get("input_modalities") or []
        outputs = architecture.get("output_modalities") or []
        horde = row.get("x_horde") or {}
        try:
            workers = int(horde.get("workers") or 0)
            queue = float(horde.get("queued") or 0)
            context = int(row.get("context_length") or 0)
            completion = int((row.get("top_provider") or {}).get("max_completion_tokens") or 0)
        except (TypeError, ValueError):
            continue
        if workers < 1 or "text" not in inputs or "text" not in outputs:
            continue
        if context < 8192 or completion < 512:
            continue
        eligible.append((queue / workers, -context, -completion, str(row["id"]), row))
    if not eligible:
        raise RuntimeError("AI Horde currently exposes no staffed text model with a usable context window")
    eligible.sort(key=lambda item: item[:4])
    return eligible[0][4]


def fetch_horde_model() -> dict:
    """Read AI Horde's live OpenAI-compatible model list and select a staffed route."""
    request = urllib.request.Request(
        HORDE_MODELS_URL,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {HORDE_SENTINEL_KEY}",
            "User-Agent": "AI-GEMS-longform-provider-preflight/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            catalog = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"AI Horde model catalogue unavailable ({type(exc).__name__})") from None
    return select_horde_model(catalog)


def smoke_test_longform_inference(api_key: str, routing_model: str = "auto:longform", attempts: int = 3) -> dict:
    """Prove the selected free route can return text, with bounded retries for transient Horde 502s."""
    max_attempts = max(1, min(int(attempts), 3))
    last_error: Exception | None = None
    for attempt in range(max_attempts):
        try:
            payload = request_json(
                "/v1/chat/completions",
                method="POST",
                payload={
                    "model": routing_model,
                    "messages": [
                        {"role": "system", "content": "You are a short provider health check."},
                        {"role": "user", "content": f"Return a short readiness token. Check {attempt + 1}."},
                    ],
                    # AI Horde rejects requests below 16 output tokens.
                    "max_tokens": 64,
                },
                bearer=api_key,
                timeout=570,
            )
            choices = payload.get("choices") or []
            message = (choices[0].get("message") or {}) if choices else {}
            content = str(message.get("content") or "").strip()
            if content:
                return payload
            last_error = RuntimeError("FreeLLMAPI live inference returned an empty completion")
        except (RuntimeError, TimeoutError, urllib.error.URLError) as exc:
            last_error = exc
        detail = " ".join(str(last_error or "empty completion").split()).casefold()
        transient = any(marker in detail for marker in (
            "http 502", "http 503", "http 504", "empty_completion",
            "empty completion", "upstream provider errors", "timed out",
            "temporary failure", "connection reset",
        ))
        if not transient or attempt + 1 >= max_attempts:
            break
        delay = min(15, 5 * (attempt + 1))
        print(
            f"FreeLLMAPI free model returned a transient upstream error; "
            f"retrying its readiness check {attempt + 1}/{max_attempts - 1} in {delay}s."
        )
        time.sleep(delay)
    raise RuntimeError(
        "FreeLLMAPI longform inference did not return text after "
        f"{max_attempts} bounded attempt(s): "
        + " ".join(str(last_error or "empty completion").split())[:220]
    )


def write_private(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def prepare_config_for_node(config_path: Path) -> tuple[int, int]:
    """Make the read-only bind mount readable only by the image's unprivileged node user."""
    identity = docker(
        [
            "run", "--rm", "--entrypoint", "sh", IMAGE, "-c",
            "printf '%s:%s\\n' \"$(id -u node)\" \"$(id -g node)\"",
        ],
        timeout=90,
    )
    if identity.returncode != 0:
        detail = " ".join((identity.stderr or identity.stdout or "").split())[:180]
        raise RuntimeError(f"Could not determine FreeLLMAPI node UID/GID: {detail or 'no Docker output'}")
    try:
        uid_text, gid_text = identity.stdout.strip().split(":", 1)
        uid, gid = int(uid_text), int(gid_text)
    except (TypeError, ValueError):
        raise RuntimeError("FreeLLMAPI image returned an invalid node UID/GID") from None

    # Set the restrictive mode while the GitHub runner still owns the file,
    # then transfer ownership to the container user. The runner cannot chmod
    # it after chown changes the owner to UID 1000.
    config_path.chmod(0o400)
    changed = subprocess.run(
        ["sudo", "chown", f"{uid}:{gid}", str(config_path)],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if changed.returncode != 0:
        detail = " ".join((changed.stderr or changed.stdout or "").split())[:180]
        raise RuntimeError(
            f"Could not set mounted config ownership for FreeLLMAPI node user "
            f"{uid}:{gid}: {detail or 'sudo chown failed'}"
        )
    return uid, gid


def container_diagnostics(redact: tuple[str, ...] = ()) -> str:
    """Return bounded, credential-redacted Docker state and startup logs."""
    state = docker(
        ["inspect", "--format", "{{.State.Status}}|{{.State.ExitCode}}|{{.State.Error}}", CONTAINER],
        timeout=15,
    )
    logs = docker(["logs", "--tail", "80", CONTAINER], timeout=30)
    raw = " ".join(
        value for value in (
            (state.stdout or "").strip(),
            (state.stderr or "").strip(),
            (logs.stdout or "").strip(),
            (logs.stderr or "").strip(),
        ) if value
    )
    for secret in redact:
        if secret:
            raw = raw.replace(secret, "[REDACTED]")
    raw = re.sub(
        r"(?i)(password|secret|token|api[_-]?key|bearer|setup code)(\s*[=:]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        raw,
    )
    return " ".join(raw.split())[-1200:] or "container returned no state or logs"


def cleanup() -> None:
    try:
        docker(["rm", "--force", CONTAINER], timeout=30)
    except Exception:
        pass
    temp_root = os.environ.get("RUNNER_TEMP")
    if temp_root:
        shutil.rmtree(Path(temp_root) / "freellmapi-longform", ignore_errors=True)


def bootstrap() -> bool:
    if os.environ.get("FREELLMAPI_ENABLED", "false").strip().lower() not in {"1", "true", "yes"}:
        print("FreeLLMAPI sidecar disabled by configuration.")
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as stream:
                stream.write("ready=false\n")
        return False

    runner_temp = os.environ.get("RUNNER_TEMP")
    github_env = os.environ.get("GITHUB_ENV")
    if not runner_temp or not github_env:
        print("::warning::FreeLLMAPI skipped: this bootstrap is intended for GitHub Actions.")
        return False

    work_dir = Path(runner_temp) / "freellmapi-longform"
    work_dir.mkdir(parents=True, exist_ok=True)
    config_path = work_dir / "config.json"
    env_path = work_dir / "container.env"
    admin_password = secrets.token_urlsafe(36)
    admin_email = f"longform-{secrets.token_hex(6)}@example.com"
    encryption_key = secrets.token_hex(32)

    # No provider keys are injected. These are the two documented anonymous
    # chat providers. Kilo gets a disabled row so FreeLLMAPI's first-install
    # keyless auto-enable cannot turn on a provider that logs prompts/outputs
    # for training.
    try:
        horde_model = fetch_horde_model()
        horde_model_id = str(horde_model["id"])
        horde_context = int(horde_model.get("context_length") or 8192)
        horde_name = horde_model_id.rsplit("/", 1)[-1]
        config = {
            "admin": {"email": admin_email, "password": admin_password},
            "keys": [
                {"platform": "ovh", "label": "anonymous-dry-run"},
                {"platform": "aihorde", "key": HORDE_SENTINEL_KEY, "label": "anonymous-dry-run"},
                {
                    "platform": "kilo",
                    "key": "disabled-by-policy",
                    "label": "excluded-privacy-policy",
                    "enabled": False,
                },
            ],
            "routing": {"strategy": "reliable"},
        }
        write_private(config_path, json.dumps(config, separators=(",", ":")) + "\n")
        write_private(
            env_path,
            "\n".join(
                [
                    f"ENCRYPTION_KEY={encryption_key}",
                    "NODE_ENV=production",
                    "PORT=3001",
                    # AI Horde is volunteer-queued. Stop upstream at nine minutes so
                    # the ten-minute renderer read deadline has room to receive the result.
                    "PROVIDER_TIMEOUT_AIHORDE=540000",
                    "FREEAPI_CONFIG_PATH=/app/freellmapi.config.json",
                    "",
                ]
            ),
        )

        docker(["rm", "--force", CONTAINER], timeout=30)
        pulled = docker(["pull", IMAGE], timeout=420)
        if pulled.returncode != 0:
            detail = " ".join((pulled.stderr or pulled.stdout or "").split())[:180]
            raise RuntimeError(
                f"FreeLLMAPI image pull failed (exit {pulled.returncode}): {detail or 'no Docker output'}"
            )

        node_uid, node_gid = prepare_config_for_node(config_path)
        print(f"FreeLLMAPI config mounted read-only for node user {node_uid}:{node_gid}.")

        started = docker(
            [
                "run",
                "--detach",
                "--name",
                CONTAINER,
                "--publish",
                "127.0.0.1:3001:3001",
                "--env-file",
                str(env_path),
                "--mount",
                f"type=bind,source={config_path},target=/app/freellmapi.config.json,readonly",
                IMAGE,
            ],
            timeout=90,
        )
        if started.returncode != 0:
            detail = " ".join((started.stderr or started.stdout or "").split())[:180]
            raise RuntimeError(
                f"FreeLLMAPI container start failed (exit {started.returncode}): {detail or 'no Docker output'}"
            )

        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            try:
                request_json("/api/ping", timeout=5)
                break
            except Exception:
                state = docker(
                    ["inspect", "--format", "{{.State.Status}}", CONTAINER],
                    timeout=10,
                )
                if state.returncode == 0 and state.stdout.strip() in {"exited", "dead"}:
                    detail = container_diagnostics((admin_password, encryption_key, admin_email))
                    raise RuntimeError(f"FreeLLMAPI container exited before health check: {detail}")
                time.sleep(3)
        else:
            detail = container_diagnostics((admin_password, encryption_key, admin_email))
            raise RuntimeError(f"FreeLLMAPI health check did not become ready: {detail}")

        login = request_json(
            "/api/auth/login",
            method="POST",
            payload={"email": admin_email, "password": admin_password},
        )
        session = login.get("token")
        if not session:
            raise RuntimeError("FreeLLMAPI dashboard session could not be created")

        # Build a dedicated named chain from the default/active profile. The
        # generic catalogue includes guard, classifier, embedding and vision
        # models; those are not valid long-form narration generators.
        # The named-chain API does not accept exclude_keywords in its profile
        # update schema. Cloning the Default chain and asking for that field leaves
        # existing guard/safeguard rows in place. Start empty instead, disable
        # catalog auto-backfill, then explicitly enable only the live text model
        # selected from AI Horde below.
        available_profiles = request_json("/api/profiles", bearer=session)
        if not isinstance(available_profiles, list):
            raise RuntimeError("FreeLLMAPI profile catalogue returned an unexpected shape")
        longform_profile = next(
            (
                row for row in available_profiles
                if isinstance(row, dict) and str(row.get("name", "")).casefold() == "longform"
            ),
            None,
        )
        if longform_profile is None:
            longform_profile = request_json(
                "/api/profiles",
                method="POST",
                payload={"name": "longform", "empty": True},
                bearer=session,
            )
        longform_profile_id = int(longform_profile.get("id") or 0)
        if longform_profile_id <= 0:
            raise RuntimeError("FreeLLMAPI could not create or resolve the empty longform model chain")

        updated_profile = request_json(
            f"/api/profiles/{longform_profile_id}",
            method="PUT",
            payload={
                "auto_include_new_models": False,
                "routing_strategy": "reliable",
            },
            bearer=session,
        )
        if not updated_profile or int(updated_profile.get("id") or longform_profile_id) != longform_profile_id:
            raise RuntimeError("FreeLLMAPI did not confirm the closed longform chain settings")

        activated = request_json(
            "/api/profiles/active",
            method="POST",
            payload={"profileId": longform_profile_id},
            bearer=session,
        )
        if int(activated.get("activeProfileId") or 0) != longform_profile_id:
            raise RuntimeError("FreeLLMAPI could not activate the curated longform chain")

        registered_model = request_json(
            "/api/models",
            method="POST",
            payload={
                "platform": "aihorde",
                "modelId": horde_model_id,
                "displayName": f"AI Horde {horde_name}",
                "contextWindow": int(horde_model.get("context_length") or 8192),
                "supportsTools": False,
            },
            bearer=session,
        )
        if not registered_model.get("success"):
            raise RuntimeError("FreeLLMAPI admin API did not register the selected AI Horde model")

        # GET /api/fallback returns the full catalog as viewed through this
        # profile: unlisted models are disabled. PUT upserts only the rows sent,
        # so enable exactly the selected AI Horde text model and nothing else.
        fallback_rows = request_json(
            f"/api/fallback?profile={longform_profile_id}",
            bearer=session,
        )
        if not isinstance(fallback_rows, list):
            raise RuntimeError("FreeLLMAPI curated fallback catalogue returned an unexpected shape")
        selected_row = next(
            (
                row for row in fallback_rows
                if isinstance(row, dict)
                and str(row.get("platform") or "").casefold() == "aihorde"
                and str(row.get("modelId") or "") == horde_model_id
            ),
            None,
        )
        if selected_row is None:
            raise RuntimeError(
                f"Selected AI Horde text model {horde_model_id!r} is missing from the FreeLLMAPI catalog"
            )
        model_db_id = int(selected_row.get("modelDbId") or 0)
        if model_db_id <= 0:
            raise RuntimeError("FreeLLMAPI selected AI Horde model has no valid modelDbId")
        enabled = request_json(
            f"/api/fallback?profile={longform_profile_id}",
            method="PUT",
            payload=[{"modelDbId": model_db_id, "priority": 1, "enabled": True}],
            bearer=session,
        )
        if not enabled.get("success"):
            raise RuntimeError("FreeLLMAPI did not enable the selected AI Horde model")

        # Verify the selected named chain contains exactly one enabled row and
        # that it is the explicit AI Horde text model, not a default guard model.
        verified_rows = request_json(
            f"/api/fallback?profile={longform_profile_id}",
            bearer=session,
        )
        enabled_rows = [
            row for row in verified_rows
            if isinstance(row, dict) and row.get("enabled") is True
        ] if isinstance(verified_rows, list) else []
        if len(enabled_rows) != 1:
            raise RuntimeError(
                f"FreeLLMAPI longform chain must have exactly one enabled generation model; found {len(enabled_rows)}"
            )
        final_row = enabled_rows[0]
        if (
            str(final_row.get("platform") or "").casefold() != "aihorde"
            or str(final_row.get("modelId") or "") != horde_model_id
        ):
            raise RuntimeError("FreeLLMAPI longform chain contains an unexpected enabled model")

        profile = request_json(
            "/api/client-profiles",
            method="POST",
            payload={"name": "longform-dry-run"},
            bearer=session,
        )
        api_key = profile.get("key")
        if not api_key:
            raise RuntimeError("FreeLLMAPI client key could not be created")

        # The OpenAI /v1/models surface may expose unified canonical model
        # IDs instead of raw provider IDs. Check the admin catalog for the exact
        # provider row and its active-chain readiness, then prove it by inference.
        model_rows = request_json("/api/models", bearer=session)
        if not isinstance(model_rows, list):
            raise RuntimeError("FreeLLMAPI admin model catalogue returned an unexpected shape")
        registered = next(
            (
                row for row in model_rows
                if isinstance(row, dict)
                and row.get("platform") == "aihorde"
                and row.get("modelId") == horde_model_id
            ),
            None,
        )
        if not registered:
            raise RuntimeError(
                f"FreeLLMAPI admin catalogue did not register selected AI Horde model {horde_model_id!r}"
            )
        if not registered.get("enabled") or not registered.get("fallbackEnabled"):
            raise RuntimeError(
                f"FreeLLMAPI AI Horde model {horde_model_id!r} is present but not enabled in the active routing chain"
            )

        # Confirm the isolated, anonymous free generation route has live capacity.
        # AI Horde can return transient 502 empty_completion errors even while the
        # model is listed as staffed; retry this readiness check a small bounded
        # number of times before disabling the optional sidecar.
        routing_model = "auto:longform"
        smoke_test_longform_inference(api_key, routing_model=routing_model, attempts=3)

        print(f"::add-mask::{api_key}")
        with open(github_env, "a", encoding="utf-8") as stream:
            stream.write(f"FREELLMAPI_API_KEY={api_key}\n")
            stream.write(f"FREELLMAPI_BASE_URL={BASE_URL}/v1\n")
            stream.write(f"FREELLMAPI_MODEL={routing_model}\n")
            stream.write(
                "FREELLMAPI_REPAIR_MODELS="
                + ",".join(DEFAULT_LONGFORM_REPAIR_MODELS)
                + "\n"
            )
            stream.write("FREELLMAPI_READY=true\n")
        github_output = os.environ.get("GITHUB_OUTPUT")
        if github_output:
            with open(github_output, "a", encoding="utf-8") as stream:
                stream.write("ready=true\n")

        # Once the server has loaded its boot-time config, remove the mounted
        # host copies. The database and generated client key remain only inside
        # the disposable container until the always() cleanup step.
        config_path.unlink(missing_ok=True)
        env_path.unlink(missing_ok=True)
        print(
            f"FreeLLMAPI ready for this dry-run: AI Horde candidate={horde_model_id}; "
            "auto:longform named chain excludes guards/classifiers/embeddings/vision; anonymous OVH/AI Horde only; Kilo disabled."
        )
        return True
    except Exception as exc:
        # The sidecar receives no provider secrets. Surface its bounded failure
        # reason so a live run can distinguish image, health, catalog, and inference
        # failures instead of reporting only an opaque exception type.
        reason = " ".join(str(exc).split())[:240] or "no diagnostic message"
        print(
            "::warning::FreeLLMAPI sidecar unavailable; the remaining configured "
            f"script providers remain active ({type(exc).__name__}: {reason})."
        )
        github_output = os.environ.get("GITHUB_OUTPUT")
        if github_output:
            with open(github_output, "a", encoding="utf-8") as stream:
                stream.write("ready=false\n")
        try:
            docker(["rm", "--force", CONTAINER], timeout=30)
        except Exception:
            pass
        return False
    finally:
        config_path.unlink(missing_ok=True)
        env_path.unlink(missing_ok=True)


if __name__ == "__main__":
    if "--cleanup" in sys.argv:
        cleanup()
    else:
        bootstrap()
