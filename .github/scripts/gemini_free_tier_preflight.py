#!/usr/bin/env python3
"""Live Gemini Free Tier preflight for the long-form YouTube workflow.

Each configured pool entry and secret alias is probed independently. Transient
failures (HTTP 429/5xx, timeouts, and empty model text) are retried with short
exponential backoff before the next key is tried. Every healthy key is exported
so generation can rotate across the pool. Logs record alias name, HTTP status
or error type, and whether non-empty text was returned. Secret values are never
printed.
"""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Callable

import requests

ALLOWED_MODELS = {"gemini-3.5-flash-lite", "gemini-3.1-flash-lite"}
DEFAULT_MODEL = "gemini-3.5-flash-lite"
MAX_OUTPUT_TOKENS = 32
MAX_ATTEMPTS = 3
BASE_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 8.0
RETRY_AFTER_CAP_SECONDS = 8.0
REQUEST_TIMEOUT = (10, 30)
TRANSIENT_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
AUTH_HTTP_STATUSES = {401, 403}

CANDIDATES = (
    ("GEMINI_API", "GEMINI_API_KEY_GEMINI_API"),
    ("GEMINI_API_KEY", "GEMINI_API_KEY_PRIMARY"),
    ("GOOGLE_API_KEY", "GEMINI_API_KEY_GOOGLE"),
    ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY_GOOGLE_GENAI"),
    ("GOOGLE_AI_API_KEY", "GEMINI_API_KEY_GOOGLE_AI"),
)
POOL_ENV_NAMES = ("GEMINI_API_KEYS",)


@dataclass
class AttemptResult:
    alias: str
    attempt: int
    http_status: int | None = None
    error_type: str | None = None
    text_returned: bool = False
    transient: bool = False
    auth_failure: bool = False
    retry_after_seconds: float | None = None
    outcome: str = "failed"


@dataclass
class AliasResult:
    alias: str
    key: str
    attempts: list[AttemptResult] = field(default_factory=list)
    passed: bool = False
    transient_only: bool = False
    auth_failure: bool = False

    @property
    def last(self) -> AttemptResult | None:
        return self.attempts[-1] if self.attempts else None


def split_key_pool(raw: str | None) -> list[str]:
    """Split a comma- or newline-separated Gemini key pool without logging values."""
    keys: list[str] = []
    seen: set[str] = set()
    for chunk in str(raw or "").replace(",", "\n").splitlines():
        key = chunk.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return keys


def configured_aliases(environ: dict[str, str] | None = None) -> list[tuple[str, str]]:
    env = environ if environ is not None else os.environ
    configured: list[tuple[str, str]] = []
    seen_keys: set[str] = set()

    pool_index = 0
    for env_name in POOL_ENV_NAMES:
        for key in split_key_pool(env.get(env_name)):
            if key in seen_keys:
                continue
            pool_index += 1
            seen_keys.add(key)
            configured.append((f"{env_name}[{pool_index}]", key))

    for alias, env_name in CANDIDATES:
        key = str(env.get(env_name) or "").strip()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        configured.append((alias, key))
    return configured


def mask_secret(key: str) -> None:
    if key:
        print("::add-mask::" + key)


def extract_generated_text(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    output_parts: list[str] = []
    for candidate in payload.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        candidate_content = candidate.get("content") or {}
        if not isinstance(candidate_content, dict):
            continue
        for part in candidate_content.get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                output_parts.append(str(part.get("text") or ""))
    return "".join(output_parts).strip()


def parse_retry_after(header_value: str | None, now: float | None = None) -> float | None:
    raw = str(header_value or "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            return None
        if retry_at.tzinfo is None:
            return None
        seconds = retry_at.timestamp() - (now if now is not None else time.time())
    if seconds < 0:
        return 0.0
    return seconds


def backoff_seconds(attempt: int, retry_after: float | None) -> float:
    exponential = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2 ** (attempt - 1)))
    if retry_after is None:
        return exponential
    return min(RETRY_AFTER_CAP_SECONDS, max(exponential, retry_after))


def classify_http_status(status: int) -> tuple[bool, bool]:
    """Return (transient, auth_failure) for an HTTP status."""
    if status in AUTH_HTTP_STATUSES:
        return False, True
    if status in TRANSIENT_HTTP_STATUSES or status >= 500:
        return True, False
    return False, False


def log_attempt(result: AttemptResult, retry_in: float | None = None) -> None:
    status = f"HTTP {result.http_status}" if result.http_status is not None else (result.error_type or "unknown_error")
    text_flag = "yes" if result.text_returned else "no"
    message = (
        f"{result.alias}: attempt {result.attempt}/{MAX_ATTEMPTS} {status}; "
        f"error_type={result.error_type or 'none'}; text_returned={text_flag}; "
        f"outcome={result.outcome}"
    )
    if retry_in is not None:
        message += f"; retrying_in={retry_in:.1f}s"
    print(message)


def log_alias_summary(result: AliasResult) -> None:
    last = result.last
    if last is None:
        print(f"{result.alias}: no attempts recorded")
        return
    status = f"HTTP {last.http_status}" if last.http_status is not None else (last.error_type or "unknown_error")
    text_flag = "yes" if last.text_returned else "no"
    print(
        f"{result.alias}: final {status}; error_type={last.error_type or 'none'}; "
        f"text_returned={text_flag}; passed={'yes' if result.passed else 'no'}; "
        f"transient_only={'yes' if result.transient_only else 'no'}; "
        f"auth_failure={'yes' if result.auth_failure else 'no'}"
    )


def probe_once(
    alias: str,
    key: str,
    model: str,
    attempt: int,
    post: Callable[..., requests.Response] | None = None,
) -> AttemptResult:
    poster = post or requests.post
    result = AttemptResult(alias=alias, attempt=attempt)
    try:
        response = poster(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "systemInstruction": {
                    "parts": [{"text": "You are a short provider connectivity check. Return exactly READY."}]
                },
                "contents": [
                    {"role": "user", "parts": [{"text": "Return exactly READY."}]}
                ],
                "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS},
            },
            timeout=REQUEST_TIMEOUT,
        )
    except requests.Timeout as exc:
        result.error_type = type(exc).__name__
        result.transient = True
        result.outcome = "timeout"
        return result
    except requests.RequestException as exc:
        result.error_type = type(exc).__name__
        result.transient = True
        result.outcome = "network_error"
        return result

    result.http_status = int(response.status_code)
    result.retry_after_seconds = parse_retry_after(response.headers.get("Retry-After"))
    try:
        payload = response.json()
    except ValueError:
        payload = {}
        result.error_type = "invalid_json"

    generated_text = extract_generated_text(payload)
    result.text_returned = bool(generated_text)
    if response.ok and result.text_returned:
        result.outcome = "passed"
        return result

    if response.ok and not result.text_returned:
        result.transient = True
        result.error_type = result.error_type or "empty_text"
        result.outcome = "empty_text"
        return result

    transient, auth_failure = classify_http_status(result.http_status)
    result.transient = transient
    result.auth_failure = auth_failure
    if auth_failure:
        result.error_type = result.error_type or "auth_failure"
        result.outcome = "auth_failure"
    elif transient:
        result.error_type = result.error_type or "transient_http"
        result.outcome = "transient_http"
    else:
        result.error_type = result.error_type or "http_error"
        result.outcome = "http_error"
    return result


def probe_alias(
    alias: str,
    key: str,
    model: str,
    post: Callable[..., requests.Response] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> AliasResult:
    sleep = sleeper or time.sleep
    alias_result = AliasResult(alias=alias, key=key)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempt_result = probe_once(alias, key, model, attempt, post=post)
        alias_result.attempts.append(attempt_result)
        if attempt_result.outcome == "passed":
            alias_result.passed = True
            log_attempt(attempt_result)
            return alias_result
        should_retry = attempt_result.transient and attempt < MAX_ATTEMPTS
        retry_in = None
        if should_retry:
            retry_in = backoff_seconds(attempt, attempt_result.retry_after_seconds)
        log_attempt(attempt_result, retry_in=retry_in)
        if not should_retry:
            break
        sleep(retry_in or 0.0)

    last = alias_result.last
    alias_result.auth_failure = bool(last and last.auth_failure)
    alias_result.transient_only = bool(last and last.transient and not last.auth_failure)
    return alias_result


def export_selected_keys(keys: list[str], github_env_path: str | None = None) -> None:
    healthy = []
    seen: set[str] = set()
    for key in keys:
        if not key or key in seen:
            continue
        seen.add(key)
        healthy.append(key)
        mask_secret(key)
    if not healthy:
        return
    path = github_env_path if github_env_path is not None else os.environ.get("GITHUB_ENV")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write("GEMINI_API_KEY=" + healthy[0] + "\n")
            stream.write("GEMINI_API_KEYS=" + ",".join(healthy) + "\n")
            stream.write("GEMINI_KEY_POOL_SIZE=" + str(len(healthy)) + "\n")


def usable_pool(results: list[AliasResult]) -> list[AliasResult]:
    """Healthy keys first, then keys that only hit transient errors."""
    passed = [result for result in results if result.passed]
    transient = [
        result
        for result in results
        if result.transient_only and not result.auth_failure and not result.passed
    ]
    return passed + transient


def require_live_http_200(environ: dict[str, str] | None = None) -> bool:
    env = environ if environ is not None else os.environ
    return str(env.get("GEMINI_PREFLIGHT_REQUIRE_PASSED") or "").strip().lower() in {"1", "true", "yes"}


def run_preflight(
    environ: dict[str, str] | None = None,
    post: Callable[..., requests.Response] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> int:
    env = environ if environ is not None else os.environ
    model = str(env.get("GEMINI_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if model not in ALLOWED_MODELS:
        raise SystemExit(f"Refusing non-Free-Tier Gemini model in preflight: {model}")

    configured = configured_aliases(env)
    if not configured:
        raise SystemExit(
            "Gemini is enabled but no key is configured. Add GEMINI_API_KEYS, GEMINI_API, "
            "GEMINI_API_KEY or one of GOOGLE_API_KEY, GOOGLE_GENERATIVE_AI_API_KEY, "
            "GOOGLE_AI_API_KEY."
        )

    print(f"Gemini preflight configured key count: {len(configured)}")
    for _, key in configured:
        mask_secret(key)

    results: list[AliasResult] = []
    for alias, key in configured:
        alias_result = probe_alias(alias, key, model, post=post, sleeper=sleeper)
        results.append(alias_result)
        log_alias_summary(alias_result)

    usable = usable_pool(results)
    if usable:
        export_selected_keys([result.key for result in usable], env.get("GITHUB_ENV"))
        passed_aliases = [result.alias for result in usable if result.passed]
        transient_aliases = [result.alias for result in usable if not result.passed]
        if passed_aliases:
            print(
                "Gemini Free Tier preflight passed using "
                + ", ".join(passed_aliases)
                + f" on {model}; usable pool size={len(usable)}."
            )
        if require_live_http_200(env) and not passed_aliases:
            print(
                "Gemini preflight requires at least one live key to return HTTP 200."
            )
            return 1
        if transient_aliases:
            print(
                f"::warning::{', '.join(transient_aliases)} hit transient Gemini preflight "
                "errors after retries; keeping those keys in the pool so downstream "
                "retry/backoff can recover."
            )
            if not passed_aliases:
                print(
                    f"Gemini Free Tier preflight kept {transient_aliases[0]} enabled on {model} "
                    "after transient errors."
                )
        print(
            "Gemini generation will rotate across the validated key pool; "
            "other script providers remain independently enabled."
        )
        return 0

    print("All configured Gemini keys failed live preflight:")
    for result in results:
        log_alias_summary(result)
    return 1


def main() -> int:
    return run_preflight()


if __name__ == "__main__":
    sys.exit(main())
