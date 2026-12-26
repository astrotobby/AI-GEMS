#!/usr/bin/env python3
"""Run the renderer with an explicitly authorized anonymous text fallback.

The renderer's FreeLLMAPI branch is only reachable after a Gemini primary
request fails. When preflight disables Gemini, that branch is skipped. This
wrapper adds anonymous FreeLLMAPI attempts after the normal provider chain has
failed, without changing the renderer or enabling any paid provider.

The anonymous route is gated by ALLOW_ANONYMOUS_FREELLMAPI=true and a key
created by the disposable sidecar. Kilo remains disabled by the sidecar.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

DEFAULT_FREELLMAPI_MODEL = "ovh:Mistral-Small-3.2-24B-Instruct-2506"
ENGAGEMENT_MIN_WORDS = 1500
ENGAGEMENT_MAX_WORDS = 2200


def _freellmapi_error_detail(exc, key):
    """Include router diagnostics without exposing credentials or large bodies."""
    parts = [str(exc)]
    response = getattr(exc, "response", None)
    if response is not None:
        headers = getattr(response, "headers", {}) or {}
        for name, value in headers.items():
            if name.lower() in {
                "x-routed-via", "x-fallback-attempts", "x-fallback-trail",
                "x-fallback-detail", "retry-after",
            }:
                parts.append(f"{name}={value}")
        body = getattr(response, "text", "") or ""
        if body:
            parts.append(body[:500])
    detail = " | ".join(parts).replace(key, "[REDACTED]")
    return detail[:900]


def _narration_word_count(text):
    # Keep this identical to the renderer's narration_word_count function.
    return len(re.findall(r"\b[\w'-]+\b", str(text or "")))


def _freellmapi_model_pool(pipeline):
    """Build a deduplicated pool and rotate after the last successful model."""
    configured_model = str(
        pipeline.env("FREELLMAPI_MODEL", DEFAULT_FREELLMAPI_MODEL)
    ).strip()
    fallback_value = str(pipeline.env("FREELLMAPI_FALLBACK_MODELS", "") or "")
    models = [configured_model] if configured_model else []
    models.extend(item.strip() for item in fallback_value.split(",") if item.strip())
    if configured_model.startswith("auto"):
        # Retain compatibility with callers that explicitly choose an automatic
        # profile. The sidecar uses explicit capable models instead.
        for candidate in ("auto:reliable", "auto:balanced", "auto:fast", "auto"):
            if candidate not in models:
                models.append(candidate)
    models = list(dict.fromkeys(model for model in models if model))
    last_model = getattr(pipeline, "_freellmapi_last_model", "")
    if last_model in models:
        index = models.index(last_model)
        models = models[index + 1:] + models[:index + 1]
    return models


def _retry_after_seconds(exc):
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) or {}
    value = headers.get("Retry-After") or headers.get("retry-after")
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _authorized_freellmapi(pipeline, prompt, system, required_words=None):
    """Try anonymous capable models, optionally enforcing a narration length."""
    if str(pipeline.env("ALLOW_ANONYMOUS_FREELLMAPI", "false")).strip().lower() != "true":
        return ""
    key = str(pipeline.env("FREELLMAPI_API_KEY", "") or "").strip()
    if not key:
        return ""
    base_url = str(pipeline.env("FREELLMAPI_BASE_URL", "http://127.0.0.1:3001/v1")).rstrip("/")
    for model in _freellmapi_model_pool(pipeline):
        attempts = 0
        while True:
            try:
                response = pipeline.requests.post(
                    base_url + "/chat/completions",
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": str(system or "")},
                            {"role": "user", "content": str(prompt)},
                        ],
                        "max_tokens": 8500,
                    },
                    timeout=pipeline.FREELLMAPI_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
                choices = payload.get("choices") or []
                message = (choices[0].get("message") or {}) if choices else {}
                content = message.get("content", "")
                if isinstance(content, list):
                    output = "".join(
                        str(part.get("text") or "")
                        for part in content
                        if isinstance(part, dict) and part.get("type") in ("text", None)
                    ).strip()
                else:
                    output = str(content or "").strip()
                if not output:
                    raise RuntimeError("FreeLLMAPI returned an empty completion")
                if required_words:
                    minimum, maximum = required_words
                    words = _narration_word_count(output)
                    if not minimum <= words <= maximum:
                        pipeline.log(
                            f"Authorized anonymous FreeLLMAPI route {model} returned "
                            f"{words} words; expected {minimum:,}-{maximum:,}; trying another model"
                        )
                        break
                headers = getattr(response, "headers", {}) or {}
                routed_via = headers.get("X-Routed-Via") or payload.get("_routed_via")
                if isinstance(routed_via, dict):
                    routed_via = f"{routed_via.get('platform', 'unknown')}/{routed_via.get('model', 'unknown')}"
                pipeline._freellmapi_last_model = model
                pipeline.log(
                    f"Authorized anonymous FreeLLMAPI completed via {routed_via or 'router fallback'} "
                    f"(requested {model})"
                )
                return output
            except Exception as exc:
                pipeline.log(
                    f"Authorized anonymous FreeLLMAPI route {model} unavailable: "
                    f"{type(exc).__name__}: {_freellmapi_error_detail(exc, key)}"
                )
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None) or getattr(exc, "code", None)
                delay = _retry_after_seconds(exc)
                if attempts == 0 and status == 429 and delay is not None and delay <= 30:
                    attempts += 1
                    wait = max(1, min(delay, 30))
                    pipeline.log(
                        f"Authorized anonymous FreeLLMAPI route {model} is briefly "
                        f"rate-limited; waiting {wait:g}s before one retry"
                    )
                    time.sleep(wait)
                    continue
                break
    return ""


def _is_engagement_revision_prompt(prompt):
    prompt = str(prompt or "")
    return (
        "Return the complete revised narration only" in prompt
        and "EDITORIAL SCORECARD FROM THE LAST REVIEW" in prompt
    )


def _repair_engagement_revision(pipeline, prompt, system, output):
    """Retry a short/long revision with other models, never bypassing the gate."""
    words = _narration_word_count(output)
    if ENGAGEMENT_MIN_WORDS <= words <= ENGAGEMENT_MAX_WORDS:
        return output
    repair_prompt = (
        f"{prompt}\n\nLENGTH REPAIR REQUIRED: The previous model response was {words} words. "
        f"Return the COMPLETE revised spoken narration with at least {ENGAGEMENT_MIN_WORDS:,} "
        f"and no more than {ENGAGEMENT_MAX_WORDS:,} words. Do not return a summary, excerpt, "
        "continuation, or editorial plan. Use new concrete details supported by the supplied "
        "source bundle when expanding; remove redundancy when shortening. Preserve all editorial "
        "instructions and source constraints above.\n"
        f"PREVIOUS SHORT RESPONSE (context only):\n{str(output or '')[:6000]}"
    )
    repair_system = str(system or "") + (
        "\nFORMAT ENFORCEMENT: Count the words before returning. The response must be a complete "
        f"spoken narration of {ENGAGEMENT_MIN_WORDS:,}-{ENGAGEMENT_MAX_WORDS:,} words, with narration only."
    )
    repaired = _authorized_freellmapi(
        pipeline,
        repair_prompt,
        repair_system,
        required_words=(ENGAGEMENT_MIN_WORDS, ENGAGEMENT_MAX_WORDS),
    )
    if repaired:
        pipeline.log(
            f"Engagement revision length repaired to {_narration_word_count(repaired)} words "
            "through the anonymous fallback"
        )
        return repaired
    # Return the original output so the renderer's existing validation emits its
    # normal error if no compliant anonymous completion was available.
    return output


def install_authorized_freellmapi_fallback(pipeline):
    """Add anonymous generation and validated length repair after normal failures."""
    original_generate_text = pipeline._generate_text

    def generate_text_with_fallback(prompt, system, model):
        try:
            output = original_generate_text(prompt, system, model)
        except Exception:
            # Preserve the original exception if the optional route is disabled,
            # has no key, or also fails. A successful normal generation never
            # enters this fallback and therefore cannot duplicate a request.
            output = _authorized_freellmapi(pipeline, prompt, system)
            if not output:
                raise
        if _is_engagement_revision_prompt(prompt):
            return _repair_engagement_revision(pipeline, prompt, system, output)
        return output

    pipeline._generate_text = generate_text_with_fallback
    return pipeline


def _load_renderer():
    renderer_scripts = Path(__file__).resolve().parents[1] / "astro-blog" / "scripts"
    if not renderer_scripts.is_dir():
        raise SystemExit(f"Renderer scripts directory is missing: {renderer_scripts}")
    # Match direct execution of astro-blog/scripts/longform_pipeline.py so its
    # sibling imports (common, build_script, generate_video, manus_pool) resolve
    # to the renderer checkout rather than AI-GEMS modules.
    sys.path.insert(0, str(renderer_scripts))
    import longform_pipeline

    return longform_pipeline


def main():
    pipeline = _load_renderer()
    install_authorized_freellmapi_fallback(pipeline)
    return pipeline.main()


if __name__ == "__main__":
    raise SystemExit(main())
