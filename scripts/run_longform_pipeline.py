#!/usr/bin/env python3
"""Run the renderer with an explicitly authorized anonymous text fallback.

The renderer's FreeLLMAPI branch is only reachable after a Gemini primary
request fails. When preflight disables Gemini, that branch is skipped. This
wrapper adds one final FreeLLMAPI attempt after the normal provider chain has
failed, without changing the renderer or enabling any paid provider.

The anonymous route is gated by ALLOW_ANONYMOUS_FREELLMAPI=true and a key
created by the disposable sidecar. Kilo remains disabled by the sidecar.
"""
from __future__ import annotations

import sys
from pathlib import Path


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


def _authorized_freellmapi(pipeline, prompt, system):
    """Try the configured anonymous route and safe automatic routing profiles."""
    if str(pipeline.env("ALLOW_ANONYMOUS_FREELLMAPI", "false")).strip().lower() != "true":
        return ""
    key = str(pipeline.env("FREELLMAPI_API_KEY", "") or "").strip()
    if not key:
        return ""
    base_url = str(pipeline.env("FREELLMAPI_BASE_URL", "http://127.0.0.1:3001/v1")).rstrip("/")
    configured_model = str(pipeline.env("FREELLMAPI_MODEL", "auto:smart")).strip()
    models = [configured_model] if configured_model else []
    if configured_model.startswith("auto"):
        for candidate in ("auto:reliable", "auto:balanced", "auto:fast", "auto"):
            if candidate not in models:
                models.append(candidate)
    for model in models:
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
            headers = getattr(response, "headers", {}) or {}
            routed_via = headers.get("X-Routed-Via") or payload.get("_routed_via")
            if isinstance(routed_via, dict):
                routed_via = f"{routed_via.get('platform', 'unknown')}/{routed_via.get('model', 'unknown')}"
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
    return ""


def install_authorized_freellmapi_fallback(pipeline):
    """Add one final anonymous attempt after the renderer's normal chain fails."""
    original_generate_text = pipeline._generate_text

    def generate_text_with_fallback(prompt, system, model):
        try:
            return original_generate_text(prompt, system, model)
        except Exception:
            # Preserve the original exception if the optional route is disabled,
            # has no key, or also fails. A successful normal generation never
            # enters this fallback and therefore cannot duplicate a request.
            output = _authorized_freellmapi(pipeline, prompt, system)
            if output:
                return output
            raise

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
