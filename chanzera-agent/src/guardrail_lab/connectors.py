from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit


GOOGLE_SERVERS = {
    "gmail": ("Gmail", "https://gmailmcp.googleapis.com/mcp/v1", "Email search, reading, drafts and mailbox actions."),
    "drive": ("Google Drive", "https://drivemcp.googleapis.com/mcp/v1", "Search, inspect, organize and create Drive files."),
    "docs": ("Google Docs", "https://docsmcp.googleapis.com/mcp/v1", "Read and create Google documents."),
    "sheets": ("Google Sheets", "https://sheetsmcp.googleapis.com/mcp/v1", "Read and update spreadsheets."),
    "slides": ("Google Slides", "https://slidesmcp.googleapis.com/mcp/v1", "Read and create presentations."),
    "calendar": ("Google Calendar", "https://calendarmcp.googleapis.com/mcp/v1", "Read calendars and manage events."),
    "chat": ("Google Chat", "https://chatmcp.googleapis.com/mcp/v1", "Search spaces and manage Chat messages."),
    "tasks": ("Google Tasks", "https://tasksmcp.googleapis.com/mcp/v1", "Read and manage task lists and tasks."),
    "people": ("Google People", "https://people.googleapis.com/mcp/v1", "Find contacts and profile information."),
}

CATALOG = {
    "github": {
        "label": "GitHub",
        "category": "Development",
        "url": "https://api.githubcopilot.com/mcp/",
        "description": "Repositories, code, issues, pull requests, Actions and security.",
        "auth": "OAuth",
    },
    **{
        name: {
            "label": values[0],
            "category": "Google Workspace",
            "url": values[1],
            "description": values[2],
            "auth": "Google OAuth",
        }
        for name, values in GOOGLE_SERVERS.items()
    },
}


class ConnectorError(ValueError):
    pass


class ConnectorManager:
    """Manages the user's OpenCode MCP catalog without copying credentials into a project."""

    def __init__(self, opencode: Any, config_path: str | Path | None = None) -> None:
        self.opencode = opencode
        self.config_path = Path(config_path) if config_path else (
            Path.home() / ".config" / "opencode" / "opencode.json"
        )

    @staticmethod
    def validate_name(value: str) -> str:
        name = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "").strip().lower()).strip("-")
        if not name or len(name) > 48:
            raise ConnectorError("Connector name must contain 1–48 letters, numbers, dashes or underscores.")
        return name

    @staticmethod
    def validate_endpoint(value: str) -> str:
        url = str(value or "").strip()
        parsed = urlsplit(url)
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ConnectorError("Enter a valid MCP endpoint URL without embedded credentials, query or fragment.")
        if parsed.scheme == "https":
            return url.rstrip("/")
        if parsed.scheme == "http":
            host = parsed.hostname.lower()
            loopback = host == "localhost"
            try:
                loopback = loopback or ipaddress.ip_address(host).is_loopback
            except ValueError:
                pass
            if loopback:
                return url.rstrip("/")
        raise ConnectorError("Custom MCP endpoints must use HTTPS; HTTP is allowed only for localhost/127.0.0.1.")

    def _config(self) -> dict[str, Any]:
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as exc:
            raise ConnectorError(f"Unable to read the OpenCode user config: {exc}") from exc
        if not isinstance(data, dict):
            raise ConnectorError("OpenCode config must be a JSON object.")
        mcp = data.setdefault("mcp", {})
        if not isinstance(mcp, dict):
            raise ConnectorError("OpenCode config mcp setting is not an object.")
        servers = mcp.setdefault("servers", {})
        if not isinstance(servers, dict):
            raise ConnectorError("OpenCode config mcp.servers setting is not an object.")
        return data

    def _save_config(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix="opencode-mcp-", suffix=".tmp", dir=str(self.config_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.config_path)
            try:
                os.chmod(self.config_path, 0o600)
            except OSError:
                pass
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    def _runtime_status(self) -> dict[str, dict[str, Any]]:
        try:
            result = self.opencode._request("GET", "/api/mcp", timeout=15)
            rows = self.opencode._data(result)
        except Exception as exc:
            return {"__runtime__": {"status": "unavailable", "error": str(exc)[:300]}}
        statuses: dict[str, dict[str, Any]] = {}
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict) or not row.get("name"):
                    continue
                state = row.get("status") or {}
                if isinstance(state, str):
                    state = {"status": state}
                statuses[str(row["name"])] = {
                    "status": str(state.get("status") or "unknown"),
                    "error": str(state.get("error") or "")[:300],
                    "integration_id": row.get("integrationID"),
                }
        elif isinstance(rows, dict):
            for name, state in rows.items():
                if isinstance(state, dict):
                    statuses[str(name)] = {
                        "status": str(state.get("status") or "unknown"),
                        "error": str(state.get("error") or "")[:300],
                    }
        return statuses

    def list_connectors(self) -> dict[str, Any]:
        data = self._config()
        configured = data.get("mcp", {}).get("servers", {})
        runtime = self._runtime_status()
        items: list[dict[str, Any]] = []
        for name, item in CATALOG.items():
            cfg = configured.get(name, {})
            live = runtime.get(name, {})
            state = live.get("status") or ("configured" if cfg else "not_configured")
            items.append({
                "id": name,
                **item,
                "configured": bool(cfg),
                "status": state,
                "error": live.get("error", ""),
                "connected": state == "connected",
                "needs_auth": state == "needs_auth",
            })
        custom = []
        for name, cfg in configured.items():
            if name in CATALOG or not isinstance(cfg, dict):
                continue
            live = runtime.get(name, {})
            state = live.get("status") or "configured"
            custom.append({
                "id": name,
                "label": name,
                "category": "Custom MCP",
                "url": cfg.get("url", ""),
                "description": "User-configured Model Context Protocol server.",
                "auth": "Server-defined",
                "configured": True,
                "status": state,
                "error": live.get("error", ""),
                "connected": state == "connected",
                "needs_auth": state == "needs_auth",
            })
        runtime_error = runtime.get("__runtime__", {})
        return {
            "connectors": items,
            "custom": custom,
            "runtime": "online" if not runtime_error else "unavailable",
            "runtime_error": runtime_error.get("error", ""),
            "config_path": str(self.config_path),
        }

    def add(self, name: str, url: str | None = None) -> dict[str, Any]:
        key = self.validate_name(name)
        if key in CATALOG:
            endpoint = CATALOG[key]["url"]
        else:
            endpoint = self.validate_endpoint(url or "")
        server_config = {"type": "remote", "url": endpoint}
        data = self._config()
        servers = data["mcp"]["servers"]
        current = servers.get(key)
        if current and current.get("url") != endpoint:
            raise ConnectorError(f"'{key}' already exists with a different endpoint. Remove it before replacing it.")
        servers[key] = server_config
        self._save_config(data)
        try:
            self.opencode._request(
                "PUT",
                f"/api/experimental/mcp/{quote(key, safe='')}",
                server_config,
                timeout=30,
            )
        except Exception as exc:
            # The persisted config is authoritative; the runtime can load it on the next session.
            return {"id": key, "configured": True, "runtime_error": str(exc)[:500]}
        return {"id": key, "configured": True, "runtime_error": ""}

    def connect(self, name: str) -> dict[str, Any]:
        key = self.validate_name(name)
        self.opencode._request(
            "POST", f"/api/experimental/mcp/{quote(key, safe='')}/connect", {}, timeout=30
        )
        return self.list_connectors()

    def disconnect(self, name: str) -> dict[str, Any]:
        key = self.validate_name(name)
        self.opencode._request(
            "POST", f"/api/experimental/mcp/{quote(key, safe='')}/disconnect", {}, timeout=30
        )
        return self.list_connectors()

    def remove(self, name: str) -> dict[str, Any]:
        key = self.validate_name(name)
        if key in ("browse", "computer-use", "mika-vpn", "mika-usb"):
            raise ConnectorError("This connector is managed by your existing desktop setup and cannot be removed here.")
        data = self._config()
        servers = data["mcp"]["servers"]
        if key not in servers:
            return {"removed": False, "id": key}
        del servers[key]
        self._save_config(data)
        try:
            self.opencode._request(
                "DELETE", f"/api/experimental/mcp/{quote(key, safe='')}", timeout=20
            )
        except Exception:
            pass
        return {"removed": True, "id": key}
