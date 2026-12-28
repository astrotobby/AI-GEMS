from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .browser import open_in_chrome, read_web_page, search_web
from .browser_agent import BrowserAgent, compact_snapshot
from .browser_interactive import ChromeBrowserBridge
from .coding_agent import OpenCodeAgent
from .connectors import ConnectorError, ConnectorManager
from .model_router import ModelRouter
from .storage import ChanzeraStore

ROOT = Path(__file__).resolve().parents[2]
BROWSER_BRIDGE = ChromeBrowserBridge(ROOT / "logs" / "uivision-mcp-bridge.log")
CODING_AGENT = OpenCodeAgent(ROOT)
CONNECTORS = ConnectorManager(CODING_AGENT)

HOST = os.environ.get("LOCAL_LLM_HOST", "127.0.0.1")
PORT = int(os.environ.get("LOCAL_LLM_PORT", "9940"))
UPSTREAM_BASE_URL = os.environ.get("LOCAL_LLM_UPSTREAM", "http://127.0.0.1:9932").rstrip("/")
UPSTREAM_TIMEOUT_SECONDS = int(os.environ.get("LOCAL_LLM_TIMEOUT", "720"))
MAX_BODY_BYTES = 16_000_000

MODEL_ROUTER = ModelRouter(local_upstream=UPSTREAM_BASE_URL)
STORE = ChanzeraStore()
BROWSER_AGENT = BrowserAgent(BROWSER_BRIDGE, MODEL_ROUTER, store=STORE)

FORWARDED_HEADERS = {
    "accept",
    "authorization",
    "content-type",
    "openai-organization",
    "openai-project",
    "x-request-id",
}


def build_upstream_url(path: str) -> str:
    """Map an OpenAI-compatible /v1 path directly to the local model server."""
    if not isinstance(path, str) or not path.startswith("/v1/"):
        raise ValueError("Only OpenAI-compatible /v1 endpoints are proxied")
    return f"{UPSTREAM_BASE_URL}{path}"


def forward_headers(headers) -> dict[str, str]:
    """Forward transport/API headers only; request content is never screened or rewritten."""
    return {
        key: value
        for key, value in headers.items()
        if key.lower() in FORWARDED_HEADERS
    }


def health_payload(upstream_ready: bool) -> dict:
    return {
        "status": "ok" if upstream_ready else "degraded",
        "moderation": "disabled",
        "classifier_backend": False,
        "upstream_backend": upstream_ready,
        "upstream_url": UPSTREAM_BASE_URL,
        "api_base_url": f"http://{HOST}:{PORT}/v1",
    }


def rewrite_model_request_body(parsed_body: dict | None, selected: dict) -> bytes | None:
    """Translate a public route ID into the actual provider model ID before forwarding."""
    if not isinstance(parsed_body, dict):
        return None
    payload = dict(parsed_body)
    payload["model"] = str(selected.get("model") or payload.get("model") or "")
    if selected.get("kind") == "huggingface":
        efforts = selected.get("reasoning_efforts") or []
        requested_effort = str(payload.get("reasoning_effort") or "high").lower()
        if efforts:
            if requested_effort not in efforts:
                requested_effort = selected.get("reasoning_default") or (
                    "high" if "high" in efforts else efforts[0]
                )
            if requested_effort in efforts:
                payload["reasoning_effort"] = requested_effort
        else:
            payload.pop("reasoning_effort", None)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class LocalModelProxyHandler(BaseHTTPRequestHandler):
    server_version = "LocalModelProxy/1.0"
    protocol_version = "HTTP/1.1"

    def _send_json(self, status: int, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded)
        self.close_connection = True

    def _local_mutation_allowed(self) -> bool:
        allowed_hosts = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        host = str(self.headers.get("Host") or "").lower()
        origin = str(self.headers.get("Origin") or "").rstrip("/").lower()
        allowed_origins = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
        return host in allowed_hosts and (not origin or origin in allowed_origins)

    def _upstream_health(self) -> bool:
        try:
            request = urllib.request.Request(f"{UPSTREAM_BASE_URL}/health", method="GET")
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status == 200
        except Exception:
            return False

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path in ("/", "/index.html"):
            page = Path(__file__).resolve().parents[2] / "web" / "index.html"
            try:
                content = page.read_bytes()
            except OSError:
                self._send_json(503, {"error": {"message": "local chat interface file is unavailable"}})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(content)
            self.close_connection = True
            return
        if parsed.path in ("/styles.css", "/app.js"):
            asset_name = parsed.path.lstrip("/")
            asset_path = Path(__file__).resolve().parents[2] / "web" / asset_name
            try:
                content = asset_path.read_bytes()
            except OSError:
                self._send_json(404, {"error": {"message": f"{asset_name} not found"}})
                return
            mime = "text/css; charset=utf-8" if asset_name.endswith(".css") else "application/javascript; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(content)
            self.close_connection = True
            return
        if parsed.path == "/data/state":
            self._send_json(200, {"state": STORE.get_all(), "db_path": str(STORE.db_path)})
            return
        if parsed.path == "/data/schedule-runs":
            self._send_json(200, {"runs": STORE.list_schedule_runs(40)})
            return
        if parsed.path == "/data/search":
            params = parse_qs(parsed.query)
            query = (params.get("q") or [""])[0]
            try:
                limit = int((params.get("limit") or ["12"])[0])
            except ValueError:
                limit = 12
            self._send_json(200, STORE.search_memory(query, limit=limit))
            return
        if parsed.path == "/browser/agent/history":
            params = parse_qs(parsed.query)
            try:
                limit = int((params.get("limit") or ["20"])[0])
            except ValueError:
                limit = 20
            self._send_json(200, {"runs": STORE.list_agent_runs(limit=limit)})
            return
        if parsed.path in ("/chanzera-logo.png", "/favicon.png", "/favicon.ico"):
            web_root = Path(__file__).resolve().parents[2] / "web"
            filename = "chanzera-logo.ico" if parsed.path.endswith(".ico") else "chanzera-logo.png"
            logo = web_root / filename
            try:
                content = logo.read_bytes()
            except OSError:
                self._send_json(404, {"error": {"message": "Chanzera.ai icon is unavailable"}})
                return
            content_type = "image/vnd.microsoft.icon" if filename.endswith(".ico") else "image/png"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(content)
            self.close_connection = True
            return
        if parsed.path == "/tools/connectors":
            try:
                self._send_json(200, CONNECTORS.list_connectors())
            except Exception as exc:
                self._send_json(503, {"runtime": "unavailable", "error": str(exc)[:800]})
            return
        if parsed.path == "/coding/status":
            try:
                self._send_json(200, CODING_AGENT.status())
            except Exception as exc:
                self._send_json(503, {"status": "unavailable", "error": str(exc)[:1200]})
            return
        if parsed.path.startswith("/coding/session/"):
            segments = parsed.path.strip("/").split("/")
            try:
                if len(segments) == 4 and segments[3] == "messages":
                    result = CODING_AGENT.messages(segments[2])
                    self._send_json(200, result if isinstance(result, dict) else {"data": result})
                    return
                if len(segments) == 3:
                    result = CODING_AGENT.session(segments[2])
                    self._send_json(200, result if isinstance(result, dict) else {"data": result})
                    return
            except Exception as exc:
                self._send_json(503, {"error": {"message": str(exc)[:1200]}})
                return
        if parsed.path == "/models/routes":
            refresh = (parse_qs(parsed.query).get("refresh") or ["0"])[0].lower() in ("1", "true", "yes")
            hf_status = MODEL_ROUTER.huggingface.status(refresh=refresh) if MODEL_ROUTER.huggingface else {"connected": False, "models_available": 0, "error": "Hugging Face provider disabled."}
            ab_status = MODEL_ROUTER.abliteration.status(refresh=refresh) if MODEL_ROUTER.abliteration else {"connected": False, "models_available": 0, "error": "Abliteration.ai provider disabled."}
            self._send_json(200, {
                "routes": MODEL_ROUTER.list_public(),
                "primary_route_id": MODEL_ROUTER.get_primary_route_id(),
                "huggingface": hf_status,
                "abliteration": ab_status,
            })
            return
        if parsed.path == "/browser/agent/status":
            self._send_json(200, BROWSER_AGENT.status())
            return
        if parsed.path == "/health":
            ready = self._upstream_health()
            self._send_json(200 if ready else 503, health_payload(ready))
            return
        if parsed.path == "/browser/status":
            self._send_json(200, {
                "status": "ok",
                "search": ["bing", "brave"],
                "read_pages": True,
                "open_in_chrome": True,
                "chrome_profile": "existing default profile",
            })
            return
        if parsed.path == "/browser/search":
            params = parse_qs(parsed.query)
            query = (params.get("q") or [""])[0]
            engine = (params.get("engine") or ["bing"])[0]
            limit = (params.get("limit") or ["8"])[0]
            try:
                result = search_web(query, limit=int(limit), engine=engine)
                self._send_json(200, result)
            except (ValueError, RuntimeError) as exc:
                self._send_json(502, {"error": {"message": str(exc)[:500]}})
            return
        if parsed.path == "/browser/read":
            params = parse_qs(parsed.query)
            url = (params.get("url") or [""])[0]
            try:
                self._send_json(200, read_web_page(url))
            except (ValueError, RuntimeError, OSError) as exc:
                self._send_json(502, {"error": {"message": str(exc)[:500]}})
            return
        if parsed.path == "/browser/interactive/screenshot":
            try:
                result = BROWSER_BRIDGE.call_tool(
                    "screenshot",
                    {"target": "chrome", "why": "Capture the active page for visual reference inspection."},
                    timeout=60,
                )
                for item in result.get("content", []):
                    if isinstance(item, dict) and item.get("type") == "image" and item.get("data"):
                        import base64
                        image_bytes = base64.b64decode(item["data"])
                        mime = str(item.get("mimeType") or "image/png")
                        self.send_response(200)
                        self.send_header("Content-Type", mime)
                        self.send_header("Content-Length", str(len(image_bytes)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(image_bytes)
                        self.close_connection = True
                        return
                self._send_json(502, {"error": {"message": BROWSER_BRIDGE._tool_text(result) or "Screenshot tool returned no image data."}})
            except Exception as exc:
                self._send_json(503, {"error": {"message": str(exc)[:900]}})
            return
        if parsed.path == "/browser/interactive/status":
            self._send_json(200, BROWSER_BRIDGE.status())
            return
        if parsed.path == "/browser/interactive/snapshot":
            params = parse_qs(parsed.query)
            mode = (params.get("mode") or ["tree"])[0]
            find = (params.get("find") or [None])[0]
            compact = (params.get("compact") or ["0"])[0] in ("1", "true", "yes")
            try:
                result = BROWSER_BRIDGE.snapshot(mode=mode, find=find)
                if compact:
                    trimmed = compact_snapshot(result.get("text", ""))
                    result = {"text": trimmed["text"], "compact": trimmed}
                self._send_json(200, result)
            except Exception as exc:
                self._send_json(503, {"error": {"message": str(exc)[:500]}, "bridge": BROWSER_BRIDGE.status()})
            return
        if parsed.path.startswith("/v1/"):
            self._proxy()
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path.startswith("/tools/connectors/"):
            if not self._local_mutation_allowed():
                self._send_json(403, {"error": {"message": "Connector changes must originate from the local Chanzera workspace."}})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 32_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                action = parsed.path.rsplit("/", 1)[-1]
                connector_id = str(body.get("id") or body.get("name") or "")
                if action == "add":
                    result = CONNECTORS.add(connector_id, body.get("url"))
                elif action == "connect":
                    result = CONNECTORS.connect(connector_id)
                elif action == "disconnect":
                    result = CONNECTORS.disconnect(connector_id)
                elif action == "remove":
                    result = CONNECTORS.remove(connector_id)
                else:
                    self._send_json(404, {"error": {"message": "unknown connector action"}})
                    return
                self._send_json(200, result)
            except (ConnectorError, ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:700]}})
            except Exception as exc:
                self._send_json(502, {"error": {"message": str(exc)[:900]}})
            return
        if parsed.path == "/data/state":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 4_000_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                key = str(body.get("key") or "").strip()
                saved = STORE.set_key(key, body.get("value"))
                self._send_json(200, saved)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:400]}})
            return
        if parsed.path in ("/models/routes", "/models/routes/delete", "/models/primary"):
            if parsed.path == "/models/primary" and not self._local_mutation_allowed():
                self._send_json(403, {"error": {"message": "Primary brain changes must originate from the local Chanzera workspace."}})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 32_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if parsed.path == "/models/routes":
                    saved = MODEL_ROUTER.save_route(body)
                    self._send_json(200, {
                        "route": saved,
                        "routes": MODEL_ROUTER.list_public(),
                        "primary_route_id": MODEL_ROUTER.get_primary_route_id(),
                    })
                elif parsed.path == "/models/primary":
                    selected = MODEL_ROUTER.set_primary_route(str(body.get("route_id") or ""))
                    self._send_json(200, {
                        "primary_route": selected,
                        "primary_route_id": MODEL_ROUTER.get_primary_route_id(),
                        "routes": MODEL_ROUTER.list_public(),
                    })
                else:
                    deleted = MODEL_ROUTER.delete_route(str(body.get("id", "")))
                    self._send_json(200 if deleted else 404, {
                        "deleted": deleted,
                        "routes": MODEL_ROUTER.list_public(),
                        "primary_route_id": MODEL_ROUTER.get_primary_route_id(),
                    })
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:400]}})
            return
        if parsed.path == "/browser/agent/run":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 32_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                state = BROWSER_AGENT.start(
                    str(body.get("goal", "")),
                    route_id=str(body.get("route_id") or body.get("model") or "").strip() or None,
                    max_steps=int(body.get("max_steps", 8)),
                    use_real_mouse=bool(body.get("use_real_mouse", True)),
                )
                self._send_json(200, state)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:400]}})
            except RuntimeError as exc:
                self._send_json(409, {"error": {"message": str(exc)[:400]}})
            return
        if parsed.path == "/browser/agent/stop":
            self._send_json(200, BROWSER_AGENT.stop())
            return
        if parsed.path == "/coding/session":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 64_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                result = CODING_AGENT.create_session(
                    str(body.get("workspace", "")),
                    str(body.get("title") or "Chanzera.ai coding task"),
                    use_shared_brain=bool(body.get("use_shared_brain", False)),
                )
                self._send_json(200, result)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:800]}})
            except Exception as exc:
                self._send_json(503, {"error": {"message": str(exc)[:1200]}})
            return
        if parsed.path.startswith("/coding/session/"):
            segments = parsed.path.strip("/").split("/")
            if len(segments) == 4 and segments[3] in ("prompt", "interrupt"):
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 64_000:
                        self._send_json(413, {"error": {"message": "request body missing or too large"}})
                        return
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    if segments[3] == "prompt":
                        result = CODING_AGENT.prompt(
                            segments[2],
                            str(body.get("text", "")),
                            use_shared_brain=bool(body.get("use_shared_brain", False)),
                        )
                    else:
                        result = CODING_AGENT.interrupt(segments[2])
                    self._send_json(200, result if isinstance(result, dict) else {"data": result})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": {"message": str(exc)[:800]}})
                except Exception as exc:
                    self._send_json(503, {"error": {"message": str(exc)[:1200]}})
                return
        if parsed.path == "/browser/open":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 32_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                result = open_in_chrome(str(body.get("url", "")))
                self._send_json(200, result)
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:400]}})
            return
        if parsed.path in (
            "/browser/interactive/reconnect",
            "/browser/interactive/navigate",
            "/browser/interactive/click",
            "/browser/interactive/fill",
            "/browser/interactive/press",
        ):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 64_000:
                    self._send_json(413, {"error": {"message": "request body missing or too large"}})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if parsed.path == "/browser/interactive/reconnect":
                    bridge_result = BROWSER_BRIDGE.call_tool(
                        "open_panel",
                        {
                            "target": "chrome",
                            "why": "Reconnect the Ui.Vision panel in the existing Google Chrome profile.",
                        },
                        timeout=45,
                    )
                    self._send_json(200, {
                        "text": BROWSER_BRIDGE._tool_text(bridge_result),
                        "bridge": BROWSER_BRIDGE.status(),
                    })
                    return
                if parsed.path == "/browser/interactive/navigate":
                    url = str(body.get("url", "")).strip()
                    result = BROWSER_BRIDGE.navigate(url)
                elif parsed.path == "/browser/interactive/click":
                    result = BROWSER_BRIDGE.click(str(body.get("ref", "")))
                elif parsed.path == "/browser/interactive/press":
                    result = BROWSER_BRIDGE.press(
                        str(body.get("ref", "")),
                        str(body.get("key", "Enter")),
                    )
                else:
                    result = BROWSER_BRIDGE.fill(
                        str(body.get("ref", "")),
                        str(body.get("text", "")),
                    )
                self._send_json(200, result)
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)[:500]}})
            except Exception as exc:
                self._send_json(503, {"error": {"message": str(exc)[:500]}, "bridge": BROWSER_BRIDGE.status()})
            return
        if parsed.path.startswith("/v1/"):
            self._proxy()
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _proxy(self) -> None:
        try:
            raw_length = self.headers.get("Content-Length", "0")
            length = int(raw_length)
            if length < 0 or length > MAX_BODY_BYTES:
                self._send_json(413, {"error": {"message": "request body is too large"}})
                return

            body = self.rfile.read(length) if length else None
            headers = forward_headers(self.headers)
            target_url = build_upstream_url(self.path)

            route_hint = (self.headers.get("X-Chanzera-Route") or "").strip()
            model_hint = ""
            parsed_body = None
            if body and self.path.startswith("/v1/chat/completions"):
                try:
                    parsed_body = json.loads(body.decode("utf-8"))
                    if isinstance(parsed_body, dict):
                        model_hint = str(parsed_body.get("model") or "").strip()
                except (ValueError, UnicodeDecodeError):
                    parsed_body = None

            selected = MODEL_ROUTER.resolve(route_hint or model_hint)
            if selected["kind"] in ("remote", "huggingface", "abliteration"):
                target_url = f"{selected['base_url']}{self.path}"
                if selected.get("api_key"):
                    headers["Authorization"] = f"Bearer {selected['api_key']}"
            if parsed_body is not None:
                rewritten = rewrite_model_request_body(parsed_body, selected)
                if rewritten is not None:
                    body = rewritten

            request = urllib.request.Request(
                target_url,
                data=body,
                headers=headers,
                method=self.command,
            )
            with urllib.request.urlopen(
                request, timeout=UPSTREAM_TIMEOUT_SECONDS
            ) as response:
                self._relay(response.status, response.headers, response)
        except urllib.error.HTTPError as exc:
            self._relay(exc.code, exc.headers, exc)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self._send_json(
                503,
                {"error": {"message": f"local model endpoint unavailable: {str(exc)[:300]}"}},
            )
        except (ValueError, UnicodeError) as exc:
            self._send_json(400, {"error": {"message": str(exc)[:300]}})
        except Exception as exc:
            self._send_json(502, {"error": {"message": f"proxy error: {str(exc)[:300]}"}})

    def _relay(self, status: int, headers, source) -> None:
        self.send_response(status)
        for name in ("Content-Type", "Content-Length", "Cache-Control", "Retry-After", "X-Request-ID"):
            value = headers.get(name)
            if value:
                self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()

        reader = getattr(source, "read1", source.read)
        while True:
            chunk = reader(8192)
            if not chunk:
                break
            self.wfile.write(chunk)
            self.wfile.flush()
        self.close_connection = True

    def log_message(self, fmt: str, *args) -> None:
        sys.stdout.write("[local-model-proxy] " + (fmt % args) + "\n")
        sys.stdout.flush()


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), LocalModelProxyHandler)
    bridge_thread = threading.Thread(
        target=BROWSER_BRIDGE.start,
        name="uivision-browser-bridge",
        daemon=True,
    )
    bridge_thread.start()
    STORE.start_scheduler(MODEL_ROUTER, interval_seconds=20.0)
    print(
        f"Local OpenAI-compatible proxy listening at http://{HOST}:{PORT}; "
        f"upstream={UPSTREAM_BASE_URL}; moderation=disabled",
        flush=True,
    )
    print(
        "Browser search/read routes enabled; Ui.Vision Chrome bridge starting in background.",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
