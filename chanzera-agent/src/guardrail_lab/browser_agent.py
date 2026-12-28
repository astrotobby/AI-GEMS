from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from . import mouse_control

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


def parse_agent_action(raw_reply: str) -> dict[str, Any]:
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
        normalized["ref"] = ref
        if action == "fill":
            normalized["text"] = str(data.get("text") or "")[:2000]
        elif action == "press":
            key = str(data.get("key") or "Enter").strip()
            normalized["key"] = key if key in _ALLOWED_KEYS else "Enter"
    return normalized


class BrowserAgent:
    """Autonomous browser automation loop with real visible mouse pointer control."""

    def __init__(self, bridge, router) -> None:
        self.bridge = bridge
        self.router = router
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "status": "idle",
            "goal": "",
            "route_id": "",
            "use_real_mouse": True,
            "steps": [],
            "last_compact_dom": "",
            "summary": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._state["running"],
                "status": self._state["status"],
                "goal": self._state["goal"],
                "route_id": self._state["route_id"],
                "use_real_mouse": self._state["use_real_mouse"],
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
        max_steps: int = 8,
        use_real_mouse: bool = True,
    ) -> dict[str, Any]:
        cleaned_goal = (goal or "").strip()
        if not cleaned_goal:
            raise ValueError("Enter a browser automation goal.")
        capped_steps = max(1, min(int(max_steps), 20))
        route = self.router.resolve(route_id)
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("Browser agent is already running. Stop it first.")
            self._stop_event.clear()
            self._state = {
                "running": True,
                "status": "running",
                "goal": cleaned_goal,
                "route_id": route["id"],
                "use_real_mouse": bool(use_real_mouse),
                "steps": [],
                "last_compact_dom": "",
                "summary": "",
            }
            self._thread = threading.Thread(
                target=self._loop,
                args=(cleaned_goal, route["id"], capped_steps, bool(use_real_mouse)),
                name="chanzera-browser-agent",
                daemon=True,
            )
            self._thread.start()
            return self.status()

    def _record_step(self, step: dict[str, Any]) -> None:
        with self._lock:
            self._state["steps"].append(step)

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

    def _execute_action(self, action: dict[str, Any], use_real_mouse: bool) -> str:
        kind = action["action"]
        if kind == "navigate":
            self.bridge.navigate(action["url"])
            return f"Navigated to {action['url']}"
        if kind == "scroll":
            delta = action["delta"]
            if use_real_mouse and mouse_control.IS_WINDOWS:
                mouse_control.scroll(delta)
                return f"Scrolled real mouse wheel ({delta})"
            return f"Scroll requested ({delta}), real mouse unavailable"
        if kind == "click":
            ref = action["ref"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None:
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.4)
                    return f"Moved real mouse to ({tx}, {ty}) and clicked ref={ref}"
            self.bridge.click(ref)
            return f"Clicked ref={ref} via Ui.Vision (coordinates unavailable)"
        if kind == "fill":
            ref = action["ref"]
            text = action["text"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None:
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.4)
                    time.sleep(0.08)
                    mouse_control.type_text(text)
                    return f"Moved real mouse to ({tx}, {ty}), clicked ref={ref}, and typed {len(text)} chars"
            self.bridge.fill(ref, text)
            return f"Filled ref={ref} via Ui.Vision ({len(text)} chars)"
        if kind == "press":
            ref = action["ref"]
            key = action["key"]
            self.bridge._refresh_and_validate_ref(ref)
            if use_real_mouse and mouse_control.IS_WINDOWS:
                pt = self._get_element_screen_point(ref)
                if pt is not None:
                    tx, ty = mouse_control.click_at(pt[0], pt[1], duration=0.35)
                    time.sleep(0.05)
                    mouse_control.press_key(key)
                    return f"Moved real mouse to ({tx}, {ty}), focused ref={ref}, and pressed {key}"
            self.bridge.press(ref, key)
            return f"Pressed {key} on ref={ref} via Ui.Vision"
        return action.get("summary") or kind

    def _loop(self, goal: str, route_id: str, max_steps: int, use_real_mouse: bool) -> None:
        history: list[str] = []
        try:
            for step_num in range(1, max_steps + 1):
                if self._stop_event.is_set():
                    with self._lock:
                        self._state["status"] = "stopped"
                        self._state["summary"] = "Stopped by user."
                    return
                if use_real_mouse and mouse_control.is_failsafe_triggered():
                    with self._lock:
                        self._state["status"] = "stopped"
                        self._state["summary"] = "Stopped by mouse top-left corner failsafe."
                    return

                snap = self.bridge.snapshot(mode="tree", max_chars=24000)
                trimmed = compact_snapshot(snap["text"])
                with self._lock:
                    self._state["last_compact_dom"] = trimmed["text"]

                user_prompt = (
                    f"Goal: {goal}\n"
                    f"Step: {step_num}/{max_steps}\n"
                    + (f"Previous steps:\n" + "\n".join(history[-5:]) + "\n" if history else "")
                    + f"\nInteractive elements:\n{trimmed['text']}"
                )
                raw_reply = self.router.chat_completion(
                    [
                        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    route_id=route_id,
                    temperature=0.1,
                    max_tokens=200,
                )
                action = parse_agent_action(raw_reply)
                if action["action"] in ("done", "error"):
                    self._record_step({
                        "step": step_num,
                        "action": action,
                        "outcome": action["summary"],
                        "elements_seen": trimmed["kept_elements"],
                    })
                    with self._lock:
                        self._state["status"] = "completed" if action["action"] == "done" else "error"
                        self._state["summary"] = action["summary"]
                    return

                outcome = self._execute_action(action, use_real_mouse)
                history.append(f"{step_num}. {action['action']} -> {outcome}")
                self._record_step({
                    "step": step_num,
                    "action": action,
                    "outcome": outcome,
                    "elements_seen": trimmed["kept_elements"],
                })
                time.sleep(0.5)

            with self._lock:
                self._state["status"] = "max_steps"
                self._state["summary"] = f"Reached step limit ({max_steps})."
        except Exception as exc:
            with self._lock:
                self._state["status"] = "error"
                self._state["summary"] = str(exc)[:500]
        finally:
            with self._lock:
                self._state["running"] = False
