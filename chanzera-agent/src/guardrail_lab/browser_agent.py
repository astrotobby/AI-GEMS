from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Any

from . import mouse_control

ACTION_RESPONSE_FORMAT = {"type": "json_object"}


def extract_valid_refs(snapshot_text: str) -> set[str]:
    """Extract numeric [ref=N] identifiers present in a snapshot."""
    return set(_REF_PATTERN.findall(snapshot_text or ""))

INTERACTIVE_ROLES = (
    "button",
    "link",
    "textbox",
    "input",
    "searchbox",
    "combobox",
    "listbox",
    "option",
    "checkbox",
    "radio",
    "switch",
    "tab",
    "menuitem",
    "slider",
    "spinbutton",
    "textarea",
    "heading",
)
_ROLE_PATTERN = re.compile(
    r"\b(" + "|".join(INTERACTIVE_ROLES) + r")\b",
    re.IGNORECASE,
)
_REF_PATTERN = re.compile(r"\[ref=(\d{1,5})\]")
_ALLOWED_KEYS = {
    "Enter", "Tab", "Escape", "Space", "ArrowUp", "ArrowDown",
    "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown",
}

AGENT_SYSTEM_PROMPT = """You are Chanzera.ai's browser automation agent.
You receive a goal and a compact list of interactive elements from the active Chrome tab.
Respond with ONLY one JSON object representing the single next action. No prose, no explanation.

Allowed JSON formats:
{"action":"click","ref":"12","reason":"short reason"}
{"action":"fill","ref":"7","text":"value to type","reason":"short reason"}
{"action":"press","ref":"7","key":"Enter","reason":"short reason"}
{"action":"navigate","url":"https://example.com","reason":"short reason"}
{"action":"scroll","delta":-400,"reason":"short reason"}
{"action":"done","summary":"what was completed"}
{"action":"error","summary":"why the goal cannot proceed"}

Rules:
- Use only numeric ref values that appear in the current element list.
- Keep reasons short. Emit valid JSON only."""


def compact_snapshot(
    raw_text: str,
    *,
    max_elements: int = 80,
    max_chars: int = 3500,
) -> dict[str, Any]:
    """Trim a Ui.Vision DOM/accessibility snapshot down to interactive elements only."""
    lines = [line.strip() for line in (raw_text or "").splitlines() if line.strip()]
    header_lines: list[str] = []
    elements: list[str] = []

    for line in lines:
        lower = line.lower()
        if lower.startswith(("url:", "title:", "page:", "- url:", "- title:")):
            if len(header_lines) < 4:
                header_lines.append(line[:220])
            continue
        has_ref = bool(_REF_PATTERN.search(line))
        has_role = bool(_ROLE_PATTERN.search(line))
        if has_ref or (has_role and len(line) <= 180):
            if len(elements) < max_elements:
                elements.append(line[:200])

    parts = header_lines + elements
    output = "\n".join(parts)
    truncated = len(output) > max_chars or len(elements) >= max_elements
    if len(output) > max_chars:
        output = output[:max_chars].rsplit("\n", 1)[0]
    return {
        "text": output,
        "total_lines": len(lines),
        "kept_elements": len(elements),
        "truncated": truncated,
    }


def parse_agent_action(raw_reply: str, *, valid_refs: set[str] | None = None) -> dict[str, Any]:
    """Extract and validate a single JSON browser action from model output."""
    text = (raw_reply or "").strip()
    if not text:
        raise ValueError("Model returned an empty action.")
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    candidate = fence.group(1) if fence else None
    if candidate is None:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError(f"No JSON object found in model reply: {text[:180]}")
        candidate = text[start : end + 1]
    data = json.loads(candidate)
    if not isinstance(data, dict):
        raise ValueError("Model action must be a JSON object.")
    action = str(data.get("action") or "").strip().lower()
    if action not in ("click", "fill", "press", "navigate", "scroll", "done", "error"):
        raise ValueError(f"Unsupported agent action: {action!r}")

    normalized: dict[str, Any] = {
        "action": action,
        "reason": str(data.get("reason") or "")[:200],
    }
    if action == "done" or action == "error":
        normalized["summary"] = str(data.get("summary") or data.get("reason") or "")[:500]
    elif action == "navigate":
        url = str(data.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("navigate action requires an http:// or https:// URL.")
        normalized["url"] = url
    elif action == "scroll":
        try:
            delta = int(data.get("delta", -400))
        except (TypeError, ValueError):
            delta = -400
        normalized["delta"] = max(-2000, min(2000, delta))
    else:
        ref = str(data.get("ref") or "").strip()
        if not re.fullmatch(r"\d{1,5}", ref):
            raise ValueError(f"{action} action requires a numeric ref.")
        if valid_refs is not None and valid_refs and ref not in valid_refs:
            sample = ", ".join(sorted(valid_refs, key=int)[:12])
            raise ValueError(f"ref={ref} is not present in the current snapshot. Valid refs include: {sample}")
        normalized["ref"] = ref
        if action == "fill":
            normalized["text"] = str(data.get("text") or "")[:2000]
        elif action == "press":
            key = str(data.get("key") or "Enter").strip()
            normalized["key"] = key if key in _ALLOWED_KEYS else "Enter"
    return normalized


class BrowserAgent:
    """Autonomous browser automation loop with real visible mouse pointer control."""

    def __init__(self, bridge, router, store: Any = None) -> None:
        self.bridge = bridge
        self.router = router
        self.store = store
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "status": "idle",
            "run_id": None,
            "goal": "",
            "route_id": "",
            "planner_route_id": "",
            "use_real_mouse": True,
            "use_vision": False,
            "steps": [],
            "last_compact_dom": "",
            "summary": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._state["running"],
                "status": self._state["status"],
                "run_id": self._state["run_id"],
                "goal": self._state["goal"],
                "route_id": self._state["route_id"],
                "planner_route_id": self._state["planner_route_id"],
                "use_real_mouse": self._state["use_real_mouse"],
                "use_vision": self._state["use_vision"],
                "steps": list(self._state["steps"]),
                "last_compact_dom": self._state["last_compact_dom"],
                "summary": self._state["summary"],
            }

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        with self._lock:
            if self._state["running"]:
                self._state["status"] = "stopping"
        return self.status()

    def start(
        self,
        goal: str,
        *,
        route_id: str | None = None,
        planner_route_id: str | None = None,
        max_steps: int = 8,
        use_real_mouse: bool = True,
        use_vision: bool = False,
        max_retries: int = 2,
    ) -> dict[str, Any]:
        cleaned_goal = (goal or "").strip()
        if not cleaned_goal:
            raise ValueError("Enter a browser automation goal.")
        capped_steps = max(1, min(int(max_steps), 20))
        capped_retries = max(0, min(int(max_retries), 4))
        route = self.router.resolve(route_id)
        planner = self.router.resolve(planner_route_id or route_id)
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("Browser agent is already running. Stop it first.")
            self._stop_event.clear()
            run_id = None
            if self.store is not None:
                try:
                    run_id = self.store.record_agent_run(
                        cleaned_goal,
                        route["id"],
                        planner_route_id=planner["id"],
                        use_real_mouse=bool(use_real_mouse),
                        use_vision=bool(use_vision),
                        status="running",
                    )
                except Exception:
                    run_id = None
            self._state = {
                "running": True,
                "status": "running",
                "run_id": run_id,
                "goal": cleaned_goal,
                "route_id": route["id"],
                "planner_route_id": planner["id"],
                "use_real_mouse": bool(use_real_mouse),
                "use_vision": bool(use_vision),
                "steps": [],
                "last_compact_dom": "",
                "summary": "",
            }
            self._thread = threading.Thread(
                target=self._loop,
                args=(
                    cleaned_goal,
                    route["id"],
                    planner["id"],
                    capped_steps,
                    bool(use_real_mouse),
                    bool(use_vision),
                    capped_retries,
                    run_id,
                ),
                name="chanzera-browser-agent",
                daemon=True,
            )
            self._thread.start()
            return self.status()

    def _record_step(self, step: dict[str, Any], run_id: int | None = None) -> None:
        with self._lock:
            self._state["steps"].append(step)
        if self.store is not None and run_id is not None:
            try:
                self.store.record_agent_step(
                    run_id,
                    int(step.get("step", 0)),
                    step.get("action") or {},
                    str(step.get("outcome") or ""),
                    targeting_mode=str(step.get("targeting_mode") or ""),
                    elements_seen=int(step.get("elements_seen", 0)),
                    retries=int(step.get("retries", 0)),
                )
            except Exception:
                pass

    def _capture_screenshot_data_url(self) -> str | None:
        """Capture an optional Chrome screenshot as a data URI for vision-capable routes."""
        try:
            result = self.bridge.call_tool(
                "screenshot",
                {"target": "chrome", "why": "Capture the active tab for hybrid DOM+vision targeting."},
                timeout=35,
            )
            for item in result.get("content", []):
                if isinstance(item, dict) and item.get("type") == "image" and item.get("data"):
                    mime = str(item.get("mimeType") or "image/png")
                    raw = item["data"]
                    if isinstance(raw, bytes):
                        raw = base64.b64encode(raw).decode("ascii")
                    return f"data:{mime};base64,{raw}"
        except Exception:
            pass
        return None

    def _get_element_screen_point(self, ref: str) -> tuple[int, int] | None:
        """Ask Chrome via Ui.Vision for the screen-space center of ref=<n>."""
        script = (
            "const box = await uiv.page.locator('ref=" + ref + "').boundingBox();"
            "const win = await uiv.page.evaluate(() => ({"
            " sx: window.screenX, sy: window.screenY,"
            " oh: window.outerHeight, ih: window.innerHeight,"
            " ow: window.outerWidth, iw: window.innerWidth,"
            " dpr: window.devicePixelRatio || 1"
            "}));"
            "if (box && win) {"
            " const chromeX = Math.max(0, (win.ow - win.iw) / 2);"
            " const chromeY = Math.max(0, win.oh - win.ih - chromeX);"
            " const px = Math.round(win.sx + chromeX + box.x + box.width / 2);"
            " const py = Math.round(win.sy + chromeY + box.y + box.height / 2);"
            " uiv.log('CHANZERA_POINT:' + px + ',' + py);"
            "}"
        )
        try:
            res = self.bridge.call_tool(
                "run_macro",
                {
                    "script": script,
                    "why": f"Locate screen coordinates for ref={ref} so the real mouse can move there.",
                    "log_limit": 2000,
                },
                timeout=35,
            )
            text = self.bridge._tool_text(res)
            match = re.search(r"CHANZERA_POINT:(-?\d+),(-?\d+)", text)
            if match:
                return int(match.group(1)), int(match.group(2))
        except Exception:
            pass
        return None

    def _execute_action(self, action: dict[str, Any], use_real_mouse: bool) -> tuple[str, str]:
        kind = action["action"]
        if kind == "navigate":
            self.bridge.navigate(action["url"])
            time.sleep(0.35)
            return f"Navigated to {action['url']}", "bridge"
        if kind == "scroll":
            delta = action["delta"]
            if use_real_mouse and mouse_control.IS_WINDOWS:
                mouse_control.scroll(delta)
                return f"Scrolled real mouse wheel ({delta})", "real_mouse"
            return f"Scroll requested ({delta}), real mouse unavailable", "dom_fallback"
        if kind == "click":
            ref = action["ref"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None and mouse_control.is_point_on_screen(pt[0], pt[1]):
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.4)
                    time.sleep(0.2)
                    return f"Moved real mouse to ({tx}, {ty}) and clicked ref={ref}", "real_mouse"
            self.bridge.click(ref)
            time.sleep(0.2)
            return f"Clicked ref={ref} via Ui.Vision (DOM fallback)", "dom_fallback"
        if kind == "fill":
            ref = action["ref"]
            text = action["text"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None and mouse_control.is_point_on_screen(pt[0], pt[1]):
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.4)
                    time.sleep(0.08)
                    mouse_control.type_text(text)
                    return f"Moved real mouse to ({tx}, {ty}), clicked ref={ref}, and typed {len(text)} chars", "real_mouse"
            self.bridge.fill(ref, text)
            return f"Filled ref={ref} via Ui.Vision ({len(text)} chars)", "dom_fallback"
        if kind == "press":
            ref = action["ref"]
            key = action["key"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None and mouse_control.is_point_on_screen(pt[0], pt[1]):
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.35)
                    time.sleep(0.05)
                    mouse_control.press_key(key)
                    return f"Moved real mouse to ({tx}, {ty}), focused ref={ref}, and pressed {key}", "real_mouse"
            self.bridge.press(ref, key)
            return f"Pressed {key} on ref={ref} via Ui.Vision", "dom_fallback"
        return action.get("summary") or kind, "none"

    def _finish_run(self, run_id: int | None, status: str, summary: str) -> None:
        with self._lock:
            self._state["status"] = status
            self._state["summary"] = summary
        if self.store is not None and run_id is not None:
            try:
                self.store.update_agent_run(run_id, status, summary)
            except Exception:
                pass

    def _request_valid_action(
        self,
        *,
        user_prompt: str,
        valid_refs: set[str],
        active_route_id: str,
        recovery_route_id: str,
        max_retries: int,
        screenshot_url: str | None = None,
    ) -> tuple[dict[str, Any], int]:
        user_content: Any = user_prompt
        if screenshot_url:
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": screenshot_url}},
            ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            route_to_use = active_route_id if attempt == 0 else recovery_route_id
            raw_reply = self.router.chat_completion(
                messages,
                route_id=route_to_use,
                temperature=0.05 if attempt > 0 else 0.1,
                max_tokens=220,
                response_format=ACTION_RESPONSE_FORMAT,
            )
            try:
                action = parse_agent_action(raw_reply, valid_refs=valid_refs)
                return action, attempt
            except ValueError as exc:
                last_error = exc
                if attempt >= max_retries:
                    break
                messages.append({"role": "assistant", "content": raw_reply[:600]})
                messages.append({
                    "role": "user",
                    "content": (
                        f"Your previous reply was invalid: {exc}\n"
                        "Return ONLY a single valid JSON object matching the allowed action formats."
                    ),
                })
        raise last_error or ValueError("Model failed to return a valid browser action.")

    def _loop(
        self,
        goal: str,
        route_id: str,
        planner_route_id: str,
        max_steps: int,
        use_real_mouse: bool,
        use_vision: bool,
        max_retries: int,
        run_id: int | None,
    ) -> None:
        history: list[str] = []
        try:
            for step_num in range(1, max_steps + 1):
                if self._stop_event.is_set():
                    self._finish_run(run_id, "stopped", "Stopped by user.")
                    return
                if use_real_mouse and mouse_control.is_failsafe_triggered():
                    self._finish_run(run_id, "stopped", "Stopped by mouse top-left corner failsafe.")
                    return

                snap = self.bridge.snapshot(mode="tree", max_chars=24000)
                trimmed = compact_snapshot(snap["text"])
                valid_refs = extract_valid_refs(trimmed["text"])
                with self._lock:
                    self._state["last_compact_dom"] = trimmed["text"]

                screenshot_url = self._capture_screenshot_data_url() if use_vision else None
                user_prompt = (
                    f"Goal: {goal}\n"
                    f"Step: {step_num}/{max_steps}\n"
                    + (f"Previous steps:\n" + "\n".join(history[-5:]) + "\n" if history else "")
                    + f"\nInteractive elements:\n{trimmed['text']}"
                )
                active_route = planner_route_id if step_num == 1 else route_id
                action, retries_used = self._request_valid_action(
                    user_prompt=user_prompt,
                    valid_refs=valid_refs,
                    active_route_id=active_route,
                    recovery_route_id=planner_route_id,
                    max_retries=max_retries,
                    screenshot_url=screenshot_url,
                )
                if action["action"] in ("done", "error"):
                    self._record_step(
                        {
                            "step": step_num,
                            "action": action,
                            "outcome": action["summary"],
                            "targeting_mode": "none",
                            "elements_seen": trimmed["kept_elements"],
                            "retries": retries_used,
                        },
                        run_id=run_id,
                    )
                    self._finish_run(
                        run_id,
                        "completed" if action["action"] == "done" else "error",
                        action["summary"],
                    )
                    return

                outcome, targeting_mode = self._execute_action(action, use_real_mouse)
                history.append(f"{step_num}. {action['action']} [{targeting_mode}] -> {outcome}")
                self._record_step(
                    {
                        "step": step_num,
                        "action": action,
                        "outcome": outcome,
                        "targeting_mode": targeting_mode,
                        "elements_seen": trimmed["kept_elements"],
                        "retries": retries_used,
                    },
                    run_id=run_id,
                )
                time.sleep(0.5)

            self._finish_run(run_id, "max_steps", f"Reached step limit ({max_steps}).")
        except Exception as exc:
            self._finish_run(run_id, "error", str(exc)[:500])
        finally:
            with self._lock:
                self._state["running"] = False
