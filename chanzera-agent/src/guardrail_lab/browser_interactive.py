from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


class ChromeBrowserBridge:
    """MCP stdio client for Ui.Vision's locally connected Chrome extension."""

    def __init__(self, log_path: str | Path | None = None) -> None:
        self.log_path = Path(log_path) if log_path else None
        self.process: subprocess.Popen | None = None
        self._incoming: queue.Queue[dict[str, Any]] = queue.Queue()
        self._write_lock = threading.RLock()
        self._id_counter = count(1)
        self._reader_threads: list[threading.Thread] = []
        self._ready = False
        self._tools: set[str] = set()
        self._last_status = "Browser bridge has not started."
        self._startup_error: str | None = None

    @property
    def ready(self) -> bool:
        return self._ready and self.process is not None and self.process.poll() is None

    def _log(self, message: str) -> None:
        if not self.log_path:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")
        except OSError:
            pass

    def _read_stdout(self) -> None:
        assert self.process and self.process.stdout
        for raw_line in self.process.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                self._log("Ignoring non-JSON bridge stdout line: " + line[:300])
                continue
            if isinstance(message, dict):
                self._incoming.put(message)
        self._log("Ui.Vision MCP stdout closed.")

    def _read_stderr(self) -> None:
        assert self.process and self.process.stderr
        for raw_line in self.process.stderr:
            line = raw_line.strip()
            if line:
                self._log(line[:1200])

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: int = 30) -> dict[str, Any]:
        if not self.process or not self.process.stdin or self.process.poll() is not None:
            raise RuntimeError("Ui.Vision MCP bridge process is not running.")
        with self._write_lock:
            request_id = next(self._id_counter)
            request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
            }
            if params is not None:
                request["params"] = params
            payload = json.dumps(request, ensure_ascii=False, separators=(",", ":"))
            try:
                self.process.stdin.write(payload + "\n")
                self.process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise RuntimeError("Could not write to the Ui.Vision MCP bridge.") from exc

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    response = self._incoming.get(timeout=min(1.0, remaining))
                except queue.Empty:
                    if self.process.poll() is not None:
                        raise RuntimeError("Ui.Vision MCP bridge stopped while waiting for a response.")
                    continue
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    error = response["error"]
                    raise RuntimeError(str(error.get("message") or error)[:700])
                result = response.get("result")
                if not isinstance(result, dict):
                    raise RuntimeError("Ui.Vision MCP bridge returned an invalid response.")
                return result
            raise TimeoutError(f"Ui.Vision operation '{method}' timed out after {timeout}s.")

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if not self.process or not self.process.stdin:
            return
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        with self._write_lock:
            self.process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            self.process.stdin.flush()

    def start(self) -> None:
        if self.ready:
            return
        self._startup_error = None
        if os.name == "nt":
            appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
            global_entry = appdata / "npm" / "node_modules" / "uivision-mcp-bridge" / "uivision-mcp-bridge.js"
            node = shutil.which("node.exe") or shutil.which("node")
            if node and global_entry.is_file():
                command = [node, str(global_entry)]
            else:
                command = ["cmd.exe", "/d", "/s", "/c", "npx -y uivision-mcp-bridge"]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            node = shutil.which("node")
            global_entry = Path.home() / ".npm-global" / "lib" / "node_modules" / "uivision-mcp-bridge" / "uivision-mcp-bridge.js"
            if node and global_entry.is_file():
                command = [node, str(global_entry)]
            else:
                command = ["npx", "-y", "uivision-mcp-bridge"]
            creationflags = 0

        try:
            self.process = subprocess.Popen(
                command,
                cwd=os.environ.get("USERPROFILE") or str(Path.home()),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            self._reader_threads = [
                threading.Thread(target=self._read_stdout, daemon=True, name="uivision-mcp-stdout"),
                threading.Thread(target=self._read_stderr, daemon=True, name="uivision-mcp-stderr"),
            ]
            for thread in self._reader_threads:
                thread.start()

            initialized = self._rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "astrotobby-local-workspace", "version": "1.0.0"},
                },
                timeout=60,
            )
            self._notify("notifications/initialized")
            catalog = self._rpc("tools/list", {}, timeout=60)
            self._tools = {
                str(item.get("name"))
                for item in catalog.get("tools", [])
                if isinstance(item, dict) and item.get("name")
            }
            self._ready = True
            self._last_status = "Ui.Vision bridge initialized."

            status = self.call_tool("bridge_status", {}, timeout=20)
            status_text = self._tool_text(status)
            self._last_status = status_text or "Ui.Vision bridge is initialized."

            if "no tool connection" in status_text.lower() or "not connected" in status_text.lower():
                try:
                    self.call_tool(
                        "open_panel",
                        {
                            "target": "chrome",
                            "why": "Reconnect the Ui.Vision panel in the existing Google Chrome session.",
                        },
                        timeout=25,
                    )
                    time.sleep(2)
                    status = self.call_tool("bridge_status", {}, timeout=20)
                    self._last_status = self._tool_text(status) or self._last_status
                except Exception as exc:
                    self._log("Ui.Vision panel wake-up: " + str(exc))
            self._log("Ui.Vision MCP initialized with tools: " + ", ".join(sorted(self._tools)))
        except Exception as exc:
            self._startup_error = str(exc)
            self._ready = False
            self._last_status = str(exc)
            if self.process is not None and self.process.poll() is None:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except Exception:
                    try:
                        self.process.kill()
                    except Exception:
                        pass
            self._log("Ui.Vision MCP startup failed: " + str(exc))

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, timeout: int = 60) -> dict[str, Any]:
        if not self.ready:
            raise RuntimeError(self._startup_error or "Ui.Vision browser bridge is still starting.")
        if self._tools and name not in self._tools:
            raise ValueError(f"Ui.Vision tool '{name}' is not available.")
        result = self._rpc(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )
        if result.get("isError"):
            raise RuntimeError(self._tool_text(result) or f"Ui.Vision tool '{name}' failed.")
        return result

    @staticmethod
    def _tool_text(result: dict[str, Any]) -> str:
        pieces = []
        for item in result.get("content", []):
            if isinstance(item, dict) and item.get("type") == "text":
                pieces.append(str(item.get("text", "")))
        return "\n".join(pieces).strip()

    def status(self) -> dict[str, Any]:
        if not self.ready:
            process_alive = self.process is not None and self.process.poll() is None
            starting = process_alive and not self._startup_error
            return {
                "status": "starting" if starting else "unavailable",
                "connected": False,
                "message": (
                    "Ui.Vision bridge is starting."
                    if starting
                    else (self._startup_error or self._last_status)
                ),
                "tools": sorted(self._tools),
            }
        try:
            result = self.call_tool("bridge_status", {}, timeout=20)
            message = self._tool_text(result)
            connected = bool(re.search(r"\d+ browser connection", message, re.IGNORECASE))
            return {
                "status": "ok" if connected else "disconnected",
                "connected": connected,
                "message": message,
                "tools": sorted(self._tools),
            }
        except Exception as exc:
            return {
                "status": "error",
                "connected": False,
                "message": str(exc),
                "tools": sorted(self._tools),
            }

    def snapshot(
        self,
        *,
        url: str | None = None,
        mode: str = "tree",
        find: str | None = None,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "mode": mode if mode in ("tree", "fields") else "tree",
            "max_chars": max(2000, min(int(max_chars), 60000)),
            "why": "Inspect the live page in the user's existing Chrome session.",
        }
        if url:
            args["url"] = url
        if find:
            args["find"] = find[:250]
        result = self.call_tool("browser_snapshot", args, timeout=90)
        return {"text": self._tool_text(result), "raw": result}

    def _refresh_and_validate_ref(self, ref_value: str) -> None:
        """Refresh Ui.Vision's transient element map immediately before an action."""
        snapshot = self.snapshot(mode="tree", max_chars=60000)
        if not re.search(rf"\[ref={re.escape(ref_value)}\]", snapshot["text"]):
            raise ValueError(
                f"Element ref={ref_value} is no longer present in the active Chrome page. "
                "Inspect the current tab again and choose a fresh reference."
            )

    def navigate(self, url: str) -> dict[str, Any]:
        target = str(url).strip()
        parsed = urlsplit(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Enter an absolute HTTP or HTTPS URL.")
        if parsed.username or parsed.password:
            raise ValueError("URLs containing embedded credentials are not supported.")
        script = "uiv.goto(" + json.dumps(target, ensure_ascii=False) + ");"
        result = self.call_tool(
            "run_macro",
            {
                "script": script,
                "look": "tree",
                "why": "Navigate the currently active tab in the user's existing Chrome session.",
                "log_limit": 6000,
            },
            timeout=180,
        )
        time.sleep(0.8)
        snapshot = self.snapshot(mode="tree", max_chars=60000)
        return {
            "text": snapshot["text"],
            "navigation_log": self._tool_text(result),
            "raw": snapshot["raw"],
        }

    def click(self, ref: str) -> dict[str, Any]:
        ref_value = str(ref).strip()
        if not re.fullmatch(r"\d{1,5}", ref_value):
            raise ValueError("Element reference must be a numeric ref from the latest browser inspection.")
        self._refresh_and_validate_ref(ref_value)
        script = f"uiv.page.click('ref={ref_value}');"
        result = self.call_tool(
            "run_macro",
            {
                "script": script,
                "look": "tree",
                "why": f"Click inspected Chrome page element ref={ref_value}.",
                "log_limit": 6000,
            },
            timeout=180,
        )
        return {"text": self._tool_text(result), "raw": result}

    def fill(self, ref: str, value: str) -> dict[str, Any]:
        ref_value = str(ref).strip()
        if not re.fullmatch(r"\d{1,5}", ref_value):
            raise ValueError("Element reference must be a numeric ref from the latest browser inspection.")
        if len(value) > 8000:
            raise ValueError("Field text exceeds the 8,000-character limit.")
        self._refresh_and_validate_ref(ref_value)
        script = "uiv.page.fill(" + json.dumps("ref=" + ref_value) + ", " + json.dumps(value, ensure_ascii=False) + ");"
        result = self.call_tool(
            "run_macro",
            {
                "script": script,
                "look": "tree",
                "why": f"Fill inspected Chrome page field ref={ref_value}.",
                "log_limit": 6000,
            },
            timeout=180,
        )
        return {"text": self._tool_text(result), "raw": result}

    def press(self, ref: str, key: str) -> dict[str, Any]:
        ref_value = str(ref).strip()
        key_value = str(key).strip()
        if not re.fullmatch(r"\d{1,5}", ref_value):
            raise ValueError("Element reference must be a numeric ref from the latest browser inspection.")
        allowed_keys = {
            "Enter", "Tab", "Escape", "Space", "ArrowUp", "ArrowDown",
            "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown",
        }
        if key_value not in allowed_keys:
            raise ValueError("Key is not in the allowed browser key list.")
        self._refresh_and_validate_ref(ref_value)
        script = (
            "uiv.page.press("
            + json.dumps("ref=" + ref_value)
            + ", "
            + json.dumps(key_value)
            + ");"
        )
        result = self.call_tool(
            "run_macro",
            {
                "script": script,
                "look": "tree",
                "why": f"Press {key_value} on inspected Chrome page element ref={ref_value}.",
                "log_limit": 6000,
            },
            timeout=180,
        )
        return {"text": self._tool_text(result), "raw": result}

    def close(self) -> None:
        self._ready = False
        process = self.process
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
        except OSError:
            pass
        try:
            process.terminate()
            process.wait(timeout=5)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        self._log("Ui.Vision MCP bridge stopped.")
