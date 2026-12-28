from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HF_ROUTER_BASE = "https://router.huggingface.co"
HF_MODELS_URL = HF_ROUTER_BASE + "/v1/models"
PREFERRED_MODELS = (
    "deepseek-ai/DeepSeek-V4.1-Flash",
    "Qwen/Qwen4-35B-A3B",
    "Qwen/Qwen3.8-27B",
    "Qwen/Qwen3.5-9B",
    "zai-org/GLM-5.4",
    "moonshotai/Kimi-K3.1-Pro",
    "deepseek-ai/DeepSeek-V4-Pro",
    "Qwen/Qwen3-Coder-Next",
)


def get_huggingface_token() -> tuple[str, str]:
    """Read the user's HF CLI token or an explicitly supplied environment token."""
    for name in ("HF_TOKEN", "HUGGINGFACE_HUB_TOKEN", "HUGGINGFACEHUB_API_TOKEN", "HUGGING_FACE_API"):
        value = str(os.environ.get(name) or "").strip()
        if value:
            return value, "environment"

    try:
        from huggingface_hub import get_token

        value = str(get_token() or "").strip()
        if value:
            return value, "huggingface-cli"
    except Exception:
        pass

    token_path = os.environ.get("HF_TOKEN_PATH")
    if token_path:
        candidates = [Path(token_path)]
    else:
        hf_home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
        candidates = [hf_home / "token", Path.home() / ".huggingface" / "token"]

    for candidate in candidates:
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value, "huggingface-cli"
    return "", "missing"


class HuggingFaceInferenceProvider:
    """Dynamic model catalogue and OpenAI-compatible routing via HF Inference Providers."""

    def __init__(self, *, cache_seconds: int = 300, timeout: int = 20) -> None:
        self.cache_seconds = max(30, int(cache_seconds))
        self.timeout = max(3, int(timeout))
        self._lock = threading.RLock()
        self._cached_at = 0.0
        self._cached_models: list[dict[str, Any]] = []
        self._last_error = ""

    @staticmethod
    def _route_id(model_id: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", model_id).strip("-").lower()
        return "hf-" + slug[:110]

    def _fetch_models(self, token: str) -> list[dict[str, Any]]:
        request = urllib.request.Request(
            HF_MODELS_URL,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "User-Agent": "Chanzera.ai/0.2",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(12_000_001)
                if len(raw) > 12_000_000:
                    raise RuntimeError("Hugging Face model catalogue exceeded the size limit.")
                data = json.loads(raw.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read(1000).decode("utf-8", errors="replace")
            raise RuntimeError(f"Hugging Face model catalogue returned HTTP {exc.code}: {detail[:400]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Hugging Face model catalogue is unreachable: {exc.reason}") from exc
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("Hugging Face returned an invalid model catalogue response.") from exc

        rows = data.get("data", []) if isinstance(data, dict) else []
        if not isinstance(rows, list):
            raise RuntimeError("Hugging Face returned an unexpected model catalogue format.")
        models: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id or len(model_id) > 240 or "/" not in model_id:
                continue
            providers = item.get("providers") or []
            live_providers = [
                str(provider.get("provider") or "")
                for provider in providers
                if isinstance(provider, dict) and str(provider.get("status") or "").lower() == "live"
            ]
            reasoning = item.get("reasoning") if isinstance(item.get("reasoning"), dict) else {}
            efforts = reasoning.get("supported_efforts") if isinstance(reasoning.get("supported_efforts"), list) else []
            architecture = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
            models.append({
                "id": model_id,
                "label": model_id,
                "providers": live_providers,
                "provider_count": len(live_providers),
                "reasoning_efforts": [str(value) for value in efforts if isinstance(value, str)],
                "reasoning_default": str(reasoning.get("default_effort") or ""),
                "context_length": self._positive_int(item.get("context_length")),
                "input_modalities": architecture.get("input_modalities") or [],
                "output_modalities": architecture.get("output_modalities") or [],
            })
        return models

    @staticmethod
    def _sort_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        priority = {model_id: index for index, model_id in enumerate(PREFERRED_MODELS)}
        return sorted(models, key=lambda item: (priority.get(item["id"], len(priority)), item["id"].lower()))

    @staticmethod
    def _positive_int(value: Any) -> int | None:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    def list_models(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        token, _source = get_huggingface_token()
        if not token:
            self._last_error = "Hugging Face token not found. Run hf auth login in the Windows account used by Chanzera."
            return []
        with self._lock:
            if not force_refresh and self._cached_models and time.monotonic() - self._cached_at < self.cache_seconds:
                return [dict(item) for item in self._cached_models]
            try:
                models = self._sort_models(self._fetch_models(token))
            except Exception as exc:
                self._last_error = str(exc)[:500]
                if self._cached_models:
                    return [dict(item) for item in self._cached_models]
                return []
            self._cached_models = models
            self._cached_at = time.monotonic()
            self._last_error = ""
            return [dict(item) for item in models]

    def routes(self) -> list[dict[str, Any]]:
        token, _source = get_huggingface_token()
        if not token:
            return []
        routes = []
        for item in self.list_models():
            model_id = item["id"]
            routes.append({
                "id": self._route_id(model_id),
                "label": str(item.get("label") or model_id) + " · Hugging Face",
                "base_url": HF_ROUTER_BASE,
                "model": model_id,
                "api_key": token,
                "kind": "huggingface",
                "provider_count": item.get("provider_count", 0),
                "reasoning_efforts": item.get("reasoning_efforts") or [],
                "context_length": item.get("context_length"),
            })
        return routes

    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        token, source = get_huggingface_token()
        if not token:
            return {
                "connected": False,
                "token_source": "missing",
                "models_available": 0,
                "error": "Hugging Face login not found. Run hf auth login on this PC.",
            }
        models = self.list_models(force_refresh=refresh)
        return {
            "connected": bool(models),
            "token_source": source,
            "models_available": len(models),
            "error": self._last_error,
        }
