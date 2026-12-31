from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

ABLITERATION_BASE_URL = "https://api.abliteration.ai"
ABLITERATION_MODELS_URL = ABLITERATION_BASE_URL + "/v1/models"
PREFERRED_MODELS = (
    "arlen-1",
    "abliterated-model-large-flash-v2",
    "abliterated-model-large-v2",
    "abliterated-model-large-flash",
    "abliterated-model-large",
    "abliterated-model",
)


def get_abliteration_api_key() -> tuple[str, str]:
    """Read an Abliteration.ai key from supported runtime environment names."""
    for name in ("ABLITERATION_API", "ABLITERATION_API_KEY", "ABLIT_KEY"):
        value = str(os.environ.get(name) or "").strip()
        if value:
            return value, name
    return "", "missing"


class AbliterationAPIProvider:
    """Dynamic model catalogue and OpenAI-compatible routing for Abliteration.ai."""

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
        return "ablit-" + slug[:110]

    def _fetch_models(self, token: str) -> list[dict[str, Any]]:
        request = urllib.request.Request(
            ABLITERATION_MODELS_URL,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "User-Agent": "Chanzera.ai/0.3",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise RuntimeError("Abliteration.ai model catalogue exceeded the size limit.")
                data = json.loads(raw.decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read(1000).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Abliteration.ai model catalogue returned HTTP {exc.code}: {detail[:350]}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Abliteration.ai model catalogue is unreachable: {exc.reason}") from exc
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("Abliteration.ai returned an invalid model catalogue response.") from exc

        rows = data.get("data", []) if isinstance(data, dict) else []
        if not isinstance(rows, list):
            raise RuntimeError("Abliteration.ai returned an unexpected model catalogue format.")
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in rows:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id or len(model_id) > 160 or model_id in seen:
                continue
            seen.add(model_id)
            models.append({"id": model_id, "label": model_id})

        priority = {model_id: index for index, model_id in enumerate(PREFERRED_MODELS)}
        return sorted(models, key=lambda item: (priority.get(item["id"], len(priority)), item["id"].lower()))

    def list_models(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        token, _source = get_abliteration_api_key()
        if not token:
            self._last_error = "Abliteration.ai API key not found. Set ABLITERATION_API, ABLITERATION_API_KEY or ABLIT_KEY."
            return []
        with self._lock:
            if not force_refresh and self._cached_models and time.monotonic() - self._cached_at < self.cache_seconds:
                return [dict(item) for item in self._cached_models]
            try:
                models = self._fetch_models(token)
            except Exception as exc:
                self._last_error = str(exc)[:450]
                if self._cached_models:
                    return [dict(item) for item in self._cached_models]
                return []
            self._cached_models = models
            self._cached_at = time.monotonic()
            self._last_error = ""
            return [dict(item) for item in models]

    def routes(self) -> list[dict[str, Any]]:
        token, _source = get_abliteration_api_key()
        if not token:
            return []
        routes = []
        for item in self.list_models():
            model_id = item["id"]
            routes.append({
                "id": self._route_id(model_id),
                "label": str(item.get("label") or model_id) + " · Abliteration.ai",
                "base_url": ABLITERATION_BASE_URL,
                "model": model_id,
                "api_key": token,
                "kind": "abliteration",
            })
        return routes

    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        token, source = get_abliteration_api_key()
        if not token:
            return {
                "connected": False,
                "key_source": "missing",
                "models_available": 0,
                "error": "Set ABLITERATION_API in the environment of the Chanzera process.",
            }
        models = self.list_models(force_refresh=refresh)
        return {
            "connected": bool(models),
            "key_source": source,
            "models_available": len(models),
            "models": [item["id"] for item in models],
            "error": self._last_error,
        }
