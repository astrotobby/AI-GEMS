from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class OpenCodeAgent:
    """Local OpenCode server manager and project-scoped coding-agent API client."""

    def __init__(self, root: str | Path, *, host: str = "127.0.0.1", port: int = 28894) -> None:
        self.root = Path(root).resolve()
        self.base_url = f"http://{host}:{port}"
        self.host = host
        self.port = port
        appdata = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        self.state_dir = appdata / "Chanzera.ai"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.credentials_path = self.state_dir / "opencode-server.json"
        self.log_path = self.root / "logs" / "opencode-agent-server.log"
        self._lock = threading.RLock()
        self._process: subprocess.Popen | None = None
        self._log_handle = None

    def _credentials(self) -> tuple[str, str]:
        if self.credentials_path.exists():
            try:
                data = json.loads(self.credentials_path.read_text(encoding="utf-8"))
                username = str(data["username"])
                password = str(data["password"])
                if username and len(password) >= 32:
                    return username, password
            except (OSError, ValueError, KeyError, TypeError):
                pass
        username = "opencode"
        password = secrets.token_urlsafe(48)
        temp = self.credentials_path.with_suffix(".tmp")
        temp.write_text(json.dumps({"username": username, "password": password}, indent=2), encoding="utf-8")
        os.replace(temp, self.credentials_path)
        try:
            os.chmod(self.credentials_path, 0o600)
        except OSError:
            pass
        return username, password

    def _headers(self) -> dict[str, str]:
        username, password = self._credentials()
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}", "Accept": "application/json"}

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: int = 25
    ) -> Any:
        headers = self._headers()
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000:
                    raise RuntimeError("OpenCode response exceeded the 8 MB limit.")
                if not raw:
                    return None
                if "json" in response.headers.get("Content-Type", "").lower():
                    return json.loads(raw.decode("utf-8", errors="replace"))
                return raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(4000).decode("utf-8", errors="replace")
            except Exception:
                detail = str(exc)
            raise RuntimeError(f"OpenCode API returned HTTP {exc.code}: {detail[:1200]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"OpenCode server is unreachable: {exc.reason}") from exc

    def ensure_started(self) -> dict[str, Any]:
        with self._lock:
            try:
                info = self._request("GET", "/api/info", timeout=4)
                if isinstance(info, dict) and info.get("version"):
                    return info
            except RuntimeError as exc:
                if "HTTP 401" in str(exc):
                    raise RuntimeError(
                        "Another OpenCode server is already using port 28894 with different credentials. "
                        "Stop that server or change CHANZERA_OPENCODE_PORT."
                    ) from exc

            if self._process is None or self._process.poll() is not None:
                executable = shutil.which("opencode") or shutil.which("opencode.cmd")
                if not executable:
                    raise RuntimeError("OpenCode CLI was not found on PATH. Install OpenCode 2.4.2 or later.")
                username, password = self._credentials()
                env = os.environ.copy()
                env["OPENCODE_SERVER_USERNAME"] = username
                env["OPENCODE_SERVER_PASSWORD"] = password
                env["NO_COLOR"] = "1"
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = self.log_path.open("a", encoding="utf-8", errors="replace")
                command = [
                    "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-Command", f"opencode serve --hostname {self.host} --port {self.port}",
                ]
                self._process = subprocess.Popen(
                    command,
                    cwd=str(Path.home()),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=self._log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    close_fds=True,
                )

            deadline = time.monotonic() + 60
            last_error = "OpenCode server is still starting."
            while time.monotonic() < deadline:
                if self._process is not None and self._process.poll() is not None:
                    try:
                        tail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2500:]
                    except OSError:
                        tail = ""
                    raise RuntimeError("OpenCode server exited during startup. " + tail[-1800:])
                try:
                    info = self._request("GET", "/api/info", timeout=3)
                    if isinstance(info, dict) and info.get("version"):
                        return info
                except RuntimeError as exc:
                    last_error = str(exc)
                    if "HTTP 401" in last_error:
                        raise RuntimeError("OpenCode port 28894 is occupied by a server with different credentials.") from exc
                time.sleep(0.6)
            raise RuntimeError("OpenCode server did not become ready: " + last_error)

    @staticmethod
    def _data(payload: Any) -> Any:
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    def status(self) -> dict[str, Any]:
        info = self.ensure_started()
        agents: list[dict[str, str]] = []
        try:
            raw = self._data(self._request("GET", "/api/agent", timeout=12))
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict):
                        agents.append({
                            "name": str(item.get("name") or item.get("id") or ""),
                            "mode": str(item.get("mode") or ""),
                            "description": str(item.get("description") or "")[:240],
                        })
        except Exception:
            pass
        return {
            "status": "online",
            "version": info.get("version"),
            "host": info.get("hostname"),
            "server_url": self.base_url,
            "agent": "build",
            "agents": agents,
        }

    @staticmethod
    def validate_workspace(workspace: str) -> Path:
        value = str(workspace or "").strip().strip('"')
        if not value:
            raise ValueError("Enter a project folder path.")
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("Workspace path must be an absolute path.")
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"Workspace folder does not exist: {value}") from exc
        if not resolved.is_dir():
            raise ValueError("Workspace path must be a directory.")
        return resolved

    def create_session(self, workspace: str, title: str | None = None) -> dict[str, Any]:
        root = self.validate_workspace(workspace)
        self.ensure_started()
        body: dict[str, Any] = {
            "title": (str(title or "Chanzera.ai coding task").strip()[:120] or "Chanzera.ai coding task"),
            "agent": "build",
            "location": {"type": "directory", "directory": str(root)},
        }
        result = self._request("POST", "/api/session", body, timeout=35)
        data = self._data(result)
        if not isinstance(data, dict) or not data.get("id"):
            raise RuntimeError("OpenCode created no session ID: " + str(result)[:1200])
        return {
            "id": data["id"],
            "title": data.get("title") or body["title"],
            "directory": str(root),
            "agent": "build",
        }

    @staticmethod
    def _validate_session_id(session_id: str) -> str:
        value = str(session_id or "").strip()
        if not value or len(value) > 128 or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in value
        ):
            raise ValueError("Invalid coding session ID.")
        return value

    def prompt(self, session_id: str, text: str) -> dict[str, Any]:
        sid = self._validate_session_id(session_id)
        instruction = str(text or "").strip()
        if not instruction:
            raise ValueError("Enter a coding task.")
        if len(instruction) > 30_000:
            raise ValueError("Coding task is too long (maximum 30,000 characters).")
        self.ensure_started()
        return self._request("POST", f"/api/session/{sid}/prompt", {"text": instruction}, timeout=30)

    def messages(self, session_id: str, limit: int = 100) -> Any:
        sid = self._validate_session_id(session_id)
        self.ensure_started()
        count = max(1, min(int(limit), 200))
        return self._request("GET", f"/api/session/{sid}/message?limit={count}&order=asc", timeout=20)

    def session(self, session_id: str) -> Any:
        sid = self._validate_session_id(session_id)
        self.ensure_started()
        return self._request("GET", f"/api/session/{sid}", timeout=15)

    def interrupt(self, session_id: str) -> Any:
        sid = self._validate_session_id(session_id)
        self.ensure_started()
        return self._request("POST", f"/api/session/{sid}/interrupt", {}, timeout=20)
