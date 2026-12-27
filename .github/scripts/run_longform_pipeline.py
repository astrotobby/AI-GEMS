#!/usr/bin/env python3
"""Run the selected renderer with bounded, tested free-text fallbacks.

The renderer remains the source of truth for research, editorial QA, rendering,
and upload safety.  This small adapter only repairs two provider failures found
in production:

* the renderer's no-Gemini branch never reaches its FreeLLMAPI block; and
* OpenRouter can spend the whole output budget on reasoning and return a
  truncated response.  Explicit free routes disable reasoning and incomplete
  responses are never retried with a smaller token budget.

The adapter is intentionally used only by the dry-run workflow.  Scheduled and
live publication continue to use the renderer's normal provider policy.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import sys


def _content_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and (
                part.get("type") in ("text", None) or "text" in part
            ):
                parts.append(str(part.get("text") or ""))
        return "".join(parts).strip()
    return str(content or "").strip()


def _safe_error(exc: BaseException) -> str:
    """Keep provider diagnostics useful without printing credentials or URLs."""
    text = str(exc)
    text = re.sub(r"https?://\S+", "[redacted-url]", text)
    text = re.sub(r"(?i)(bearer\s+)[^\s]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(sk-(?:cp|or-v1)-)[A-Za-z0-9_-]+", r"\1[REDACTED]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:300]


def _install_openrouter_adapter(module) -> None:
    original = getattr(module, "_generate_with_openrouter", None)
    if original is None:
        return

    def free_openrouter(prompt, system=""):
        # Paid routing is deliberately left to the renderer's original policy.
        if module.env("ALLOW_PAID_OPENROUTER_FALLBACK", "false").strip().lower() == "true":
            return original(prompt, system)
        api_key = module.env("OPENROUTER_API_KEY")
        if not api_key:
            return ""

        configured = module.env("OPENROUTER_FALLBACK_MODELS", "").strip()
        if not configured:
            configured = module.env("OPENROUTER_MODEL", "openrouter/free").strip() or "openrouter/free"
        models = []
        for value in configured.split(","):
            model = value.strip()
            if not model or model in models:
                continue
            # Never allow a paid route through an adapter intended for free-only
            # production.  The dynamic alias and explicit :free IDs are safe.
            if model.casefold() == "openrouter/free" or model.casefold().endswith(":free"):
                models.append(model)
        if not models:
            models = ["openrouter/free"]

        try:
            max_tokens = int(module.env("OPENROUTER_MAX_TOKENS", "8192"))
        except (TypeError, ValueError):
            max_tokens = 8192
        max_tokens = max(512, min(max_tokens, 8192))
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = module.OPENROUTER_REQUEST_TIMEOUT
        for model in models[:6]:
            try:
                response = module.requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": str(system or "Follow the user's instructions exactly. Use only supplied evidence."),
                            },
                            {"role": "user", "content": str(prompt)},
                        ],
                        "max_tokens": max_tokens,
                        "temperature": 0.4,
                        # This is different from reasoning.exclude: it prevents
                        # reasoning tokens from consuming the output budget.
                        "reasoning": {"effort": "none"},
                    },
                    timeout=timeout,
                )
                response.raise_for_status()
                payload = response.json()
                choices = payload.get("choices") or []
                choice = choices[0] if choices else {}
                finish = str(choice.get("finish_reason") or "").casefold()
                if finish in {"length", "max_tokens"}:
                    module.log(
                        f"OpenRouter free route {model} returned a truncated response; "
                        "discarding it without lowering the token cap."
                    )
                    continue
                output = _content_text((choice.get("message") or {}).get("content", ""))
                if not output:
                    module.log(f"OpenRouter free route {model} returned empty content; trying the next route.")
                    continue
                actual = str(payload.get("model") or model)
                module.log(f"OpenRouter completed text generation via {actual} with reasoning disabled.")
                return output
            except module.requests.RequestException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                detail = ""
                response_obj = getattr(exc, "response", None)
                if response_obj is not None:
                    try:
                        detail = str((response_obj.json().get("error") or {}).get("message") or response_obj.text or "")
                    except Exception:
                        detail = str(getattr(response_obj, "text", "") or "")
                module.log(
                    f"OpenRouter free route {model} failed (HTTP {status or 'network'}): "
                    f"{_safe_error(detail or exc)}"
                )
                # A mandatory-reasoning model rejects effort=none.  Moving to
                # another explicit free route is safer than silently enabling
                # reasoning or retrying with a smaller output budget.
                continue
            except Exception as exc:
                module.log(
                    f"OpenRouter free route {model} failed ({type(exc).__name__}): {_safe_error(exc)}"
                )
        return ""

    module._generate_with_openrouter = free_openrouter


def _aihorde_enabled(module) -> bool:
    return module.env("AI_HORDE_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


def _longform_requested(prompt) -> bool:
    text = str(prompt or "").casefold()
    return "spoken words" in text or "narration must be" in text or "word count" in text


def _json_requested(prompt) -> bool:
    text = str(prompt or "").casefold()
    return any(
        marker in text
        for marker in (
            "return only valid json",
            "return only the exact json schema",
            "return json with",
            "return one json object",
            "return a json object",
            "return json:",
        )
    )


def _json_object_text(output) -> str:
    """Keep a valid JSON object, or reject prose instead of inventing fields."""
    text = str(output or "").strip()
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return text
    except (TypeError, ValueError, json.JSONDecodeError):
        pass

    # Some AI Horde workers add a short preamble or a code fence. Accept only
    # one complete object with no non-fence trailing commentary. If the object
    # itself is malformed, return it unchanged so the renderer's existing JSON
    # repair path can make its normal validation decision.
    start = text.find("{")
    if start < 0:
        raise RuntimeError("AI Horde returned prose instead of the requested JSON object")
    try:
        value, end = json.JSONDecoder().raw_decode(text[start:])
    except (TypeError, ValueError, json.JSONDecodeError):
        return text
    if not isinstance(value, dict):
        raise RuntimeError("AI Horde returned a JSON value instead of an object")
    remainder = text[start + end:].strip()
    if remainder not in {"", "```"}:
        raise RuntimeError("AI Horde returned ambiguous JSON with trailing content")
    return text[start:start + end]


def _aihorde_models(module) -> list[dict]:
    """Return only live AI Horde models with an online chat worker."""
    cached = getattr(module, "_aihorde_model_catalog_cache", None)
    if cached is not None:
        return cached

    api_key = module.env("AI_HORDE_API_KEY", "0000000000").strip() or "0000000000"
    response = module.requests.get(
        "https://oai.aihorde.net/v1/models",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "X-Title": "AI-GEMS long-form dry run",
        },
        timeout=(10, 30),
    )
    response.raise_for_status()
    payload = response.json()
    rows = payload.get("data") or [] if isinstance(payload, dict) else []
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or "").strip()
        # AI Horde's OpenAI front rejects model variants containing a colon.
        if not model_id or ":" in model_id:
            continue
        horde = row.get("x_horde") or {}
        workers = horde.get("workers") if isinstance(horde, dict) else None
        if workers is not None:
            try:
                workers = int(workers)
            except (TypeError, ValueError):
                workers = 0
            if workers < 1:
                continue
        else:
            workers = 1
        queued = horde.get("queued", 0) if isinstance(horde, dict) else 0
        try:
            queued = max(0, int(float(queued or 0)))
        except (TypeError, ValueError):
            queued = 0
        try:
            context = int(row.get("context_length") or 0)
        except (TypeError, ValueError):
            context = 0
        provider = row.get("top_provider") or {}
        max_completion = provider.get("max_completion_tokens") if isinstance(provider, dict) else None
        try:
            max_completion = int(max_completion or 0)
        except (TypeError, ValueError):
            max_completion = 0
        model_name = model_id.casefold()
        candidates.append(
            {
                "id": model_id,
                "workers": workers,
                "queued": queued,
                "context": context,
                "max_completion": max_completion,
                "reasoning": any(word in model_name for word in ("reasoning", "think", "deepseek-r1")),
            }
        )
    candidates.sort(
        key=lambda row: (
            row["reasoning"],
            row["queued"] > 0,
            row["queued"],
            -row["max_completion"],
            -row["context"],
            -row["workers"],
            row["id"].casefold(),
        )
    )
    # The caller applies the prompt-specific bound and keeps at most four
    # attempts. Never use an automatic alias or a paid provider.
    module._aihorde_model_catalog_cache = candidates
    return candidates


def _generate_aihorde(module, prompt, system=""):
    """Generate through AI Horde's anonymous, worker-backed chat front."""
    models = _aihorde_models(module)
    if _longform_requested(prompt):
        longform = [
            row for row in models
            if row["max_completion"] >= 4096 and row["context"] >= 16384
        ]
        if longform:
            models = longform
    models = models[:4]
    if not models:
        raise RuntimeError("AI Horde exposed no online chat models")
    api_key = module.env("AI_HORDE_API_KEY", "0000000000").strip() or "0000000000"
    anonymous = api_key == "0000000000"
    # Anonymous AI Horde workers currently require kudos above 4,096 tokens.
    # A registered key can use the higher ceiling, but never exceed 8,192.
    token_ceiling = 4096 if anonymous else 8192
    try:
        max_tokens = int(module.env("AI_HORDE_MAX_TOKENS", str(token_ceiling)))
    except (TypeError, ValueError):
        max_tokens = token_ceiling
    max_tokens = max(16, min(max_tokens, token_ceiling))
    json_requested = _json_requested(prompt)
    failures = []
    for model in models:
        # Respect a worker's declared completion limit, but never raise the
        # adapter's ceiling. Truncated output is discarded, not repaired by
        # silently lowering the cap again.
        request_tokens = max_tokens
        if model["max_completion"] >= 16:
            request_tokens = min(request_tokens, model["max_completion"])
        system_text = str(system or "Follow the user's instructions exactly. Use only supplied evidence.")
        if json_requested:
            system_text += (
                "\n\nOUTPUT CONTRACT: Return exactly one JSON object with the requested fields. "
                "Do not return prose, Markdown, a code fence, or multiple objects."
            )
        body = {
            "model": model["id"],
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": str(prompt)},
            ],
            "max_tokens": request_tokens,
            "temperature": 0.4,
        }
        # Do not send optional worker features here. AI Horde model cards are
        # aggregates and can be stale; max_tokens, messages and model are the
        # portable contract. Strict output validation below remains mandatory.
        try:
            response = module.requests.post(
                "https://oai.aihorde.net/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-Title": "AI-GEMS long-form dry run",
                },
                json=body,
                timeout=(15, 300),
            )
            response.raise_for_status()
            payload = response.json()
            choices = payload.get("choices") or []
            choice = choices[0] if choices else {}
            finish = str(choice.get("finish_reason") or "").casefold()
            if finish in {"length", "max_tokens"}:
                raise RuntimeError("AI Horde returned a truncated completion; refusing incomplete editorial output")
            output = _content_text((choice.get("message") or {}).get("content", ""))
            if not output:
                raise RuntimeError("AI Horde returned an empty completion")
            if json_requested:
                output = _json_object_text(output)
            module.log(f"AI Horde completed text generation via {payload.get('model') or model['id']}.")
            return output
        except Exception as exc:
            detail = _safe_error(exc)
            response_obj = getattr(exc, "response", None)
            if response_obj is not None:
                body_text = getattr(response_obj, "text", "") or ""
                if body_text:
                    detail += f"; response={_safe_error(body_text)}"
            failures.append((model["id"], exc, detail))
            module.log(
                f"AI Horde model {model['id']} failed ({type(exc).__name__}: {detail}); "
                "trying the next online worker model."
            )
    last_model, last_exc, detail = failures[-1]
    raise RuntimeError(
        f"AI Horde fallback failed across {len(failures)} online model(s); "
        f"last model {last_model} failed ({type(last_exc).__name__}: {detail})"
    ) from last_exc


def _install_freellmapi_adapter(module) -> None:
    original = module._generate_text
    original_opencode = getattr(module, "_generate_with_free_opencode", None)

    if original_opencode is not None:
        def opencode_with_freellmapi_priority(prompt, system=""):
            # The hosted free OpenCode pool is currently quota-exhausted and each
            # model can wait for the full CLI timeout.  A ready disposable router
            # is the safer dry-run fallback; do not stall on known-dead routes.
            if module.env("FREELLMAPI_API_KEY"):
                module.log("Skipping exhausted OpenCode fallback because FreeLLMAPI is ready")
                return ""
            return original_opencode(prompt, system)

        module._generate_with_free_opencode = opencode_with_freellmapi_priority

    def generate_once(prompt, system, model):
        original_error = None
        try:
            output = original(prompt, system, model)
            if output:
                return output
        except Exception as exc:
            original_error = exc
            # Preserve the original failure when no optional fallback is on.
            if not module.env("FREELLMAPI_API_KEY") and not _aihorde_enabled(module):
                raise
            module.log(
                f"Renderer provider chain failed ({type(exc).__name__}); "
                "trying the free dry-run fallbacks."
            )

        if _aihorde_enabled(module):
            try:
                output = _generate_aihorde(module, prompt, system)
                if output:
                    return output
            except Exception as exc:
                module.log(
                    f"Direct AI Horde fallback failed ({type(exc).__name__}: {_safe_error(exc)}); "
                    "trying the next configured free route."
                )

        api_key = module.env("FREELLMAPI_API_KEY")
        if not api_key:
            if original_error is not None:
                raise original_error
            raise RuntimeError("No renderer text provider returned output and no free fallback is configured")
        base_url = module.env("FREELLMAPI_BASE_URL", "http://127.0.0.1:3001/v1").rstrip("/")
        free_model = str(module.env("FREELLMAPI_MODEL", "auto:smart") or "auto:smart").strip() or "auto:smart"
        free_models = [free_model]
        for value in module.env("FREELLMAPI_FALLBACK_MODELS", "").split(","):
            value = value.strip()
            if not value or value in free_models:
                continue
            # The sidecar supplies explicit ready models.  Do not silently
            # re-enter the unreliable automatic router as a fallback.
            if value.casefold() in {"auto", "fusion"} or value.casefold().startswith("auto:"):
                continue
            free_models.append(value)
        free_models = free_models[:4]
        try:
            max_tokens = int(module.env("FREELLMAPI_MAX_TOKENS", "8500"))
        except (TypeError, ValueError):
            max_tokens = 8500
        max_tokens = max(16, min(max_tokens, 8500))
        failures = []
        for free_model in free_models:
            try:
                response = module.requests.post(
                    base_url + "/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json={
                        "model": free_model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                        "max_tokens": max_tokens,
                    },
                    timeout=(15, 600),
                )
                response.raise_for_status()
                payload = response.json()
                choices = payload.get("choices") or []
                choice = choices[0] if choices else {}
                finish = str(choice.get("finish_reason") or "").casefold()
                if finish in {"length", "max_tokens"}:
                    raise RuntimeError("FreeLLMAPI returned a truncated completion; refusing incomplete editorial output")
                output = _content_text((choice.get("message") or {}).get("content", ""))
                if not output:
                    raise RuntimeError("FreeLLMAPI returned an empty completion")
                routed_via = response.headers.get("X-Routed-Via") or payload.get("_routed_via")
                if isinstance(routed_via, dict):
                    routed_via = f"{routed_via.get('platform', 'unknown')}/{routed_via.get('model', 'unknown')}"
                module.log(f"FreeLLMAPI completed text generation via {routed_via or 'router fallback'}.")
                return output
            except Exception as exc:
                detail = _safe_error(exc)
                response_obj = getattr(exc, "response", None)
                if response_obj is not None:
                    body = getattr(response_obj, "text", "") or ""
                    if body:
                        detail += f"; response={_safe_error(body)}"
                    routed = getattr(response_obj, "headers", {}).get("X-Routed-Via")
                    if routed:
                        detail += f"; routed_via={_safe_error(routed)}"
                failures.append((free_model, exc, detail))
                module.log(
                    f"FreeLLMAPI model {free_model} failed ({type(exc).__name__}: {detail}); "
                    "trying the next explicit route."
                )
        last_model, last_exc, detail = failures[-1]
        raise RuntimeError(
            f"FreeLLMAPI fallback failed across {len(failures)} explicit model(s); "
            f"last model {last_model} failed ({type(last_exc).__name__}: {detail})"
        ) from last_exc

    def generate_with_length_guard(prompt, system, model):
        output = generate_once(prompt, system, model)
        if "return the complete revised narration" not in str(prompt).casefold():
            return output

        minimum = max(1, int(getattr(module, "MIN_LONGFORM_WORDS", 1500)))
        maximum = max(minimum, int(getattr(module, "MAX_LONGFORM_WORDS", 2200)))

        def word_count(value):
            return len(re.findall(r"\b[\w'-]+\b", str(value or "")))

        trim = getattr(module, "trim_narration_to_word_limit", None)
        if word_count(output) > maximum and trim:
            output = trim(output, maximum)

        # A free model can answer a rewrite request with a short summary even
        # when the renderer correctly requires a full-length revision.  Ask for
        # only the missing continuation, using the same source bundle, rather
        # than lowering the renderer's editorial minimum.
        for _ in range(2):
            words = word_count(output)
            if words >= minimum:
                return output
            needed = minimum - words
            marker = "SOURCE BUNDLE:"
            if marker in str(prompt):
                source_context = str(prompt).split(marker, 1)[1][:14000]
            else:
                source_context = str(prompt)[-12000:]
            continuation_prompt = (
                f"Continue the previous revised narration with at least {needed} additional spoken words. "
                "Preserve the verified story and material facts. Do not invent dates, quotes, numbers, "
                "people, motives, events, or causal links. Do not repeat the previous narration. "
                "Return only the additional narration, with no headings, bullets, labels, URLs, or preamble.\n\n"
                f"PREVIOUS NARRATION:\n{output}\n\nSOURCE BUNDLE:\n{source_context}"
            )
            continuation = generate_once(continuation_prompt, system, model)
            if not continuation:
                break
            candidate = f"{output} {continuation}".strip()
            if word_count(candidate) > maximum and trim:
                candidate = trim(candidate, maximum)
            output = candidate
            module.log(
                f"Revision continuation added text; current length: {word_count(output)} words "
                f"(required {minimum}-{maximum})."
            )
        return output

    module._generate_text = generate_with_length_guard


def main() -> int:
    renderer_root = Path(os.environ.get("LONGFORM_RENDERER_ROOT", "../astro-blog")).resolve()
    pipeline = renderer_root / "scripts" / "longform_pipeline.py"
    if not pipeline.is_file():
        raise SystemExit(f"Renderer pipeline not found: {pipeline}")
    # Match direct execution of scripts/longform_pipeline.py: its sibling
    # modules (common, build_script, generate_video, manus_pool) must be imported
    # from the selected renderer checkout, not from AI-GEMS.
    sys.path.insert(0, str(pipeline.parent))
    spec = importlib.util.spec_from_file_location("astro_blog_longform_pipeline", pipeline)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Cannot load renderer pipeline: {pipeline}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _install_openrouter_adapter(module)
    _install_freellmapi_adapter(module)
    module.log("Using the bounded dry-run provider adapter; renderer publishing safeguards are unchanged.")
    try:
        result = int(module.main() or 0)
        if result:
            module.log(f"Renderer returned exit status {result}")
        return result
    except BaseException as exc:
        # The renderer normally catches Exception itself.  Preserve a visible
        # marker for SystemExit/KeyboardInterrupt or another BaseException so a
        # nonzero exit is not mistaken for a provider or quality-gate result.
        if not isinstance(exc, SystemExit) or exc.code not in (None, 0):
            print(
                f"[blog2video] Adapter fatal {type(exc).__name__}: {_safe_error(exc)}",
                file=sys.stderr,
                flush=True,
            )
        raise


if __name__ == "__main__":
    raise SystemExit(main())
