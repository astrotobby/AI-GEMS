from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime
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
    def shared_provider_config_path() -> Path:
        configured = str(os.environ.get("OPENCODE_CONFIG") or "").strip()
        if configured:
            path = Path(configured).expanduser()
            if path.suffix.lower() in (".json", ".jsonc"):
                return path
            return path / "opencode.json"
        return Path.home() / ".config" / "opencode" / "opencode.json"

    def configure_shared_brain_provider(self) -> dict[str, Any]:
        """Register Chanzera's local OpenAI-compatible primary route in OpenCode."""
        self.ensure_started()
        config_path = self.shared_provider_config_path()
        if config_path.suffix.lower() == ".jsonc":
            raise RuntimeError(
                "The selected OpenCode config is JSONC. Set OPENCODE_CONFIG to the active opencode.json file "
                "before enabling the shared brain; the existing config was left untouched."
            )
        config: dict[str, Any] = {}
        if config_path.exists():
            try:
                parsed = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"Could not safely parse OpenCode config {config_path.name}: {exc}") from exc
            if not isinstance(parsed, dict):
                raise RuntimeError("OpenCode config root must be a JSON object.")
            config = parsed

        providers = config.get("providers")
        if providers is None:
            providers = {}
        if not isinstance(providers, dict):
            raise RuntimeError("OpenCode providers config is not an object; left it unchanged.")

        provider_id = "chanzera-shared"
        provider = providers.get(provider_id)
        if provider is None:
            provider = {}
        if not isinstance(provider, dict):
            raise RuntimeError(f"OpenCode provider '{provider_id}' is not an object; left it unchanged.")

        settings = provider.get("settings")
        if settings is None:
            settings = {}
        if not isinstance(settings, dict):
            raise RuntimeError("OpenCode shared provider settings are not an object; left them unchanged.")
        settings["baseURL"] = "http://127.0.0.1:9940/v1"

        models = provider.get("models")
        if models is None:
            models = {}
        if not isinstance(models, dict):
            raise RuntimeError("OpenCode shared provider models are not an object; left them unchanged.")
        model = models.get("primary")
        if model is None:
            model = {}
        if not isinstance(model, dict):
            raise RuntimeError("OpenCode shared model entry is not an object; left it unchanged.")
        model.update({
            "name": "Chanzera Primary Brain",
            "modelID": "chanzera-primary",
            "capabilities": {
                "tools": True,
                "input": ["text"],
                "output": ["text"],
            },
            "limit": {"context": 32768, "output": 4096},
        })
        models["primary"] = model
        provider.update({
            "name": "Chanzera Shared Brain",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": settings,
            "models": models,
        })

        # Chanzera's current OpenCode profile uses a default-deny provider.use
        # policy. Add a single explicit allow rule without altering other rules.
        policies = config.get("policies")
        if policies is None:
            policies = []
        if not isinstance(policies, list):
            raise RuntimeError("OpenCode policies config is not a list; left it unchanged.")
        has_allow = any(
            isinstance(rule, dict)
            and rule.get("action") == "provider.use"
            and rule.get("resource") == provider_id
            and rule.get("effect") == "allow"
            for rule in policies
        )
        if not has_allow:
            policies.append({
                "action": "provider.use",
                "resource": provider_id,
                "effect": "allow",
            })
        config["policies"] = policies

        existing_providers = dict(providers)
        existing_providers[provider_id] = provider
        config["providers"] = existing_providers
        config_path.parent.mkdir(parents=True, exist_ok=True)

        current = json.dumps(config, ensure_ascii=False, sort_keys=True)
        try:
            old = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        except OSError as exc:
            raise RuntimeError(f"Could not read OpenCode config {config_path.name}: {exc}") from exc
        if old:
            try:
                old_obj = json.loads(old)
            except ValueError:
                old_obj = None
        else:
            old_obj = None
        new_obj = json.loads(current)
        if old_obj != new_obj:
            if config_path.exists():
                backup = config_path.with_name(
                    config_path.stem + ".pre-chanzera-shared-" + datetime.now().strftime("%Y%m%d-%H%M%S") + config_path.suffix
                )
                shutil.copy2(config_path, backup)
            temp = config_path.with_suffix(config_path.suffix + ".tmp")
            temp.write_text(json.dumps(new_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temp, config_path)

        # OpenCode watches its configuration. Verify that the live server sees the provider.
        try:
            live = self._data(self._request("GET", "/api/provider", timeout=15))
            live_text = json.dumps(live, ensure_ascii=False).lower()
            if provider_id not in live_text:
                raise RuntimeError(
                    "The shared provider was written to OpenCode config but is not visible in the live provider catalogue. "
                    "OpenCode may need a controlled reload before coding sessions can select it."
                )
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Could not verify Chanzera provider with the live OpenCode server: {exc}") from exc

        return {
            "provider_id": provider_id,
            "model_id": "primary",
            "model_ref": provider_id + "/primary",
            "base_url": "http://127.0.0.1:9940/v1",
            "config_path": str(config_path),
        }

    def switch_session_to_default_model(self, session_id: str) -> dict[str, Any]:
        """Restore the model configured as OpenCode's global default for this session."""
        sid = self._validate_session_id(session_id)
        config_path = self.shared_provider_config_path()
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Could not read OpenCode's configured default model: {exc}") from exc
        model_ref = str(config.get("model") or "").strip()
        if "/" not in model_ref:
            raise RuntimeError("OpenCode's configured default model must use provider/model format.")
        provider_id, model_id = model_ref.split("/", 1)
        result = self._request(
            "POST",
            f"/api/session/{sid}/model",
            {"model": {"providerID": provider_id, "id": model_id}},
            timeout=20,
        )
        return {
            "session_id": sid,
            "provider_id": provider_id,
            "model_id": model_id,
            "model_ref": model_ref,
            "result": result,
        }

    def switch_session_to_shared_brain(self, session_id: str) -> dict[str, Any]:
        sid = self._validate_session_id(session_id)
        shared = self.configure_shared_brain_provider()
        result = self._request(
            "POST",
            f"/api/session/{sid}/model",
            {"model": {"providerID": shared["provider_id"], "id": shared["model_id"]}},
            timeout=20,
        )
        return {
            "session_id": sid,
            "provider_id": shared["provider_id"],
            "model_id": shared["model_id"],
            "model_ref": shared["model_ref"],
            "result": result,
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

    def create_session(
        self, workspace: str, title: str | None = None, *, use_shared_brain: bool = False
    ) -> dict[str, Any]:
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
        created = {
            "id": data["id"],
            "title": data.get("title") or body["title"],
            "directory": str(root),
            "agent": "build",
            "model": "Chanzera Primary Brain" if use_shared_brain else "OpenCode configured default",
        }
        if use_shared_brain:
            created["shared_brain"] = self.switch_session_to_shared_brain(str(data["id"]))
        return created

    @staticmethod
    def _validate_session_id(session_id: str) -> str:
        value = str(session_id or "").strip()
        if not value or len(value) > 128 or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in value
        ):
            raise ValueError("Invalid coding session ID.")
        return value

    def prompt(
        self, session_id: str, text: str, *, use_shared_brain: bool = False
    ) -> dict[str, Any]:
        sid = self._validate_session_id(session_id)
        instruction = str(text or "").strip()
        if not instruction:
            raise ValueError("Enter a coding task.")
        if len(instruction) > 30_000:
            raise ValueError("Coding task is too long (maximum 30,000 characters).")
        self.ensure_started()
        if use_shared_brain:
            self.switch_session_to_shared_brain(sid)
        else:
            self.switch_session_to_default_model(sid)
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
