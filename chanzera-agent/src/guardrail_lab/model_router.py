from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .abliteration import AbliterationAPIProvider
from .huggingface import HuggingFaceInferenceProvider

DEFAULT_LOCAL_ID = "local-qwen"
DEFAULT_LOCAL_MODEL = "qwen3-0.6b-heretic-abliterated"
DEFAULT_LOCAL_URL = "http://127.0.0.1:9932"


def _default_config_path() -> Path:
    custom = os.environ.get("CHANZERA_PROVIDERS_PATH")
    if custom:
        return Path(custom)
    appdata = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return appdata / "Chanzera.ai" / "providers.json"


def _sanitize_route_id(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", (value or "").strip().lower()).strip("-")
    if not cleaned or len(cleaned) > 64:
        raise ValueError("Route ID must be 1–64 letters, numbers, dots, underscores, or hyphens.")
    return cleaned


def _validate_base_url(url: str) -> str:
    parsed = urlsplit((url or "").strip().rstrip("/"))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Base URL must be an absolute http:// or https:// address.")
    if parsed.username or parsed.password:
        raise ValueError("Base URL must not contain embedded credentials.")
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return f"{parsed.scheme}://{parsed.netloc}{path}"


class ModelRouter:
    """Stores and routes OpenAI-compatible local and remote LLM brains."""

    def __init__(
        self,
        local_upstream: str = DEFAULT_LOCAL_URL,
        config_path: Path | None = None,
        *,
        enable_huggingface: bool = True,
        huggingface_provider: HuggingFaceInferenceProvider | None = None,
        abliteration_provider: AbliterationAPIProvider | None = None,
    ) -> None:
        self.local_upstream = _validate_base_url(local_upstream)
        self.config_path = Path(config_path) if config_path else _default_config_path()
        self.huggingface = huggingface_provider or (HuggingFaceInferenceProvider() if enable_huggingface else None)
        self.abliteration = abliteration_provider or AbliterationAPIProvider()
        self._lock = threading.RLock()

    def _local_route(self) -> dict[str, Any]:
        return {
            "id": DEFAULT_LOCAL_ID,
            "label": "Local Qwen3-0.6B (Abliterated)",
            "base_url": self.local_upstream,
            "model": DEFAULT_LOCAL_MODEL,
            "api_key": "",
            "kind": "local",
        }

    def _load_config(self) -> dict[str, Any]:
        if not self.config_path.exists():
            return {}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_config(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.config_path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.config_path)

    def _load_remote_routes(self) -> list[dict[str, Any]]:
        data = self._load_config()
        items = data.get("routes", [])
        routes: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or "").strip()
            if not rid or rid == DEFAULT_LOCAL_ID:
                continue
            base_url = str(item.get("base_url") or "").strip()
            model = str(item.get("model") or "").strip()
            if not base_url or not model:
                continue
            routes.append({
                "id": rid,
                "label": str(item.get("label") or model)[:80],
                "base_url": base_url.rstrip("/"),
                "model": model[:160],
                "api_key": str(item.get("api_key") or ""),
                "kind": "remote",
            })
        return routes

    def _save_remote_routes(self, routes: list[dict[str, Any]]) -> None:
        data = self._load_config()
        data["routes"] = routes
        self._save_config(data)

    @staticmethod
    def _primary_id_for(routes: list[dict[str, Any]], configured: str = "") -> str:
        if configured and any(route.get("id") == configured for route in routes):
            return configured
        return DEFAULT_LOCAL_ID

    def get_primary_route_id(self) -> str:
        routes = self.list_routes()
        return self._primary_id_for(routes, str(self._load_config().get("primary_route_id") or ""))

    def set_primary_route(self, route_id: str) -> dict[str, Any]:
        key = str(route_id or "").strip()
        if not key or key in ("chanzera-primary", "primary"):
            raise ValueError("Choose a concrete model route for the shared primary brain.")
        routes = self.list_routes()
        selected = next((route for route in routes if route.get("id") == key or route.get("model") == key), None)
        if selected is None:
            raise ValueError("The selected model route is not currently available.")
        data = self._load_config()
        data["primary_route_id"] = selected["id"]
        self._save_config(data)
        return {
            "id": selected["id"],
            "label": selected["label"],
            "model": selected["model"],
            "kind": selected["kind"],
            "primary_route_id": selected["id"],
        }

    def list_routes(self) -> list[dict[str, Any]]:
        with self._lock:
            routes = [self._local_route(), *self._load_remote_routes()]
            if self.huggingface is not None:
                routes.extend(self.huggingface.routes())
            if self.abliteration is not None:
                routes.extend(self.abliteration.routes())
            return routes

    def list_public(self) -> list[dict[str, Any]]:
        public = []
        for route in self.list_routes():
            item = {
                "id": route["id"],
                "label": route["label"],
                "base_url": route["base_url"],
                "model": route["model"],
                "kind": route["kind"],
                "has_api_key": bool(route.get("api_key")),
            }
            if route["kind"] == "huggingface":
                item.update({
                    "provider_count": route.get("provider_count", 0),
                    "reasoning_efforts": route.get("reasoning_efforts", []),
                    "context_length": route.get("context_length"),
                })
            public.append(item)
        return public

    def resolve(self, identifier: str | None) -> dict[str, Any]:
        routes = self.list_routes()
        key = (identifier or "").strip()
        if key in ("", "chanzera-primary", "primary"):
            key = self._primary_id_for(
                routes, str(self._load_config().get("primary_route_id") or "")
            )
        for route in routes:
            if route["id"] == key or route["model"] == key:
                return route
        # A stale UI selection falls back to the configured primary brain, not a
        # hard-coded provider; the primary resolver itself safely defaults local.
        fallback_id = self._primary_id_for(
            routes, str(self._load_config().get("primary_route_id") or "")
        )
        return next((route for route in routes if route["id"] == fallback_id), routes[0])

    def save_route(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            rid = _sanitize_route_id(str(payload.get("id") or payload.get("label") or payload.get("model") or ""))
            if rid == DEFAULT_LOCAL_ID:
                raise ValueError("The built-in local route cannot be overwritten.")
            base_url = _validate_base_url(str(payload.get("base_url") or ""))
            model = str(payload.get("model") or "").strip()
            if not model or len(model) > 160:
                raise ValueError("Model name is required (max 160 characters).")
            label = str(payload.get("label") or model).strip()[:80]
            incoming_key = payload.get("api_key")

            routes = self._load_remote_routes()
            existing = next((r for r in routes if r["id"] == rid), None)
            api_key = (
                str(incoming_key).strip()
                if incoming_key is not None and str(incoming_key).strip() != ""
                else (existing["api_key"] if existing else "")
            )
            entry = {
                "id": rid,
                "label": label,
                "base_url": base_url,
                "model": model,
                "api_key": api_key,
                "kind": "remote",
            }
            routes = [r for r in routes if r["id"] != rid]
            routes.append(entry)
            self._save_remote_routes(routes)
            return {
                "id": entry["id"],
                "label": entry["label"],
                "base_url": entry["base_url"],
                "model": entry["model"],
                "kind": entry["kind"],
                "has_api_key": bool(entry["api_key"]),
            }

    def delete_route(self, route_id: str) -> bool:
        rid = str(route_id or "").strip()
        if rid == DEFAULT_LOCAL_ID:
            raise ValueError("The built-in local route cannot be deleted.")
        with self._lock:
            routes = self._load_remote_routes()
            kept = [r for r in routes if r["id"] != rid]
            if len(kept) == len(routes):
                return False
            self._save_remote_routes(kept)
            config = self._load_config()
            if config.get("primary_route_id") == rid:
                config["primary_route_id"] = DEFAULT_LOCAL_ID
                self._save_config(config)
            return True

    def chat_completion(
        self,
        messages: list[dict[str, str]],
        *,
        route_id: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 256,
        timeout: int = 120,
    ) -> str:
        route = self.resolve(route_id)
        url = f"{route['base_url']}/v1/chat/completions"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if route.get("api_key"):
            headers["Authorization"] = f"Bearer {route['api_key']}"
        body = json.dumps(
            {
                "model": route["model"],
                "messages": messages,
                "temperature": float(temperature),
                "max_tokens": int(max_tokens),
                "stream": False,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read(1500).decode("utf-8", errors="replace")
            raise RuntimeError(f"Model '{route['label']}' returned HTTP {exc.code}: {detail[:500]}") from exc
        except Exception as exc:
            raise RuntimeError(f"Model '{route['label']}' unreachable: {str(exc)[:300]}") from exc
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"Model '{route['label']}' returned no choices.")
        message = choices[0].get("message") or {}
        return str(message.get("content") or "").strip()
