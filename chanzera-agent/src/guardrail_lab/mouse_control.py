from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1

VIRTUAL_KEYS = {
    "Enter": 0x0D,
    "Tab": 0x09,
    "Escape": 0x1B,
    "Space": 0x20,
    "Backspace": 0x08,
    "Delete": 0x2E,
    "ArrowUp": 0x26,
    "ArrowDown": 0x28,
    "ArrowLeft": 0x25,
    "ArrowRight": 0x27,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
}


class FailsafeTriggered(RuntimeError):
    """Raised when the user moves the pointer to the top-left corner."""


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


def _user32():
    if not IS_WINDOWS:
        raise RuntimeError("Real OS mouse control is only supported on Windows.")
    return ctypes.windll.user32


def get_screen_size() -> tuple[int, int]:
    user32 = _user32()
    return int(user32.GetSystemMetrics(SM_CXSCREEN)), int(user32.GetSystemMetrics(SM_CYSCREEN))


def get_cursor_pos() -> tuple[int, int]:
    user32 = _user32()
    pt = _POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        raise RuntimeError("Failed to read the current mouse cursor position.")
    return int(pt.x), int(pt.y)


def is_failsafe_triggered() -> bool:
    if not IS_WINDOWS:
        return False
    x, y = get_cursor_pos()
    return x <= 2 and y <= 2


def _ease_in_out_cubic(t: float) -> float:
    if t < 0.5:
        return 4.0 * t * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def move_cursor_smooth(
    target_x: int,
    target_y: int,
    *,
    duration: float = 0.35,
    steps: int = 24,
    check_failsafe: bool = True,
) -> tuple[int, int]:
    """Visibly glide the real Windows mouse pointer to (target_x, target_y)."""
    user32 = _user32()
    width, height = get_screen_size()
    tx = max(0, min(int(round(target_x)), max(0, width - 1)))
    ty = max(0, min(int(round(target_y)), max(0, height - 1)))
    sx, sy = get_cursor_pos()

    if check_failsafe and sx <= 2 and sy <= 2:
        raise FailsafeTriggered("Mouse failsafe triggered (cursor in top-left corner).")

    count = max(1, int(steps))
    pause = max(0.004, float(duration) / count)
    for i in range(1, count + 1):
        if check_failsafe and i > 1 and is_failsafe_triggered():
            raise FailsafeTriggered("Mouse failsafe triggered (cursor moved to top-left corner).")
        eased = _ease_in_out_cubic(i / count)
        nx = int(round(sx + (tx - sx) * eased))
        ny = int(round(sy + (ty - sy) * eased))
        user32.SetCursorPos(nx, ny)
        time.sleep(pause)
    user32.SetCursorPos(tx, ty)
    return tx, ty


def click_at(
    x: int,
    y: int,
    *,
    button: str = "left",
    double: bool = False,
    duration: float = 0.35,
) -> tuple[int, int]:
    """Glide the real mouse pointer to (x, y) and perform a real click."""
    tx, ty = move_cursor_smooth(x, y, duration=duration)
    user32 = _user32()
    if button == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    time.sleep(0.06)
    clicks = 2 if double else 1
    for idx in range(clicks):
        user32.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.04)
        user32.mouse_event(up, 0, 0, 0, 0)
        if idx + 1 < clicks:
            time.sleep(0.07)
    return tx, ty


def scroll(delta: int = -360) -> None:
    """Scroll the mouse wheel at the current pointer position."""
    user32 = _user32()
    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(delta), 0)


def _send_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    user32 = _user32()
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=None)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def type_text(text: str, *, delay: float = 0.015) -> None:
    """Type Unicode text using real Windows keyboard input events."""
    for ch in str(text):
        if is_failsafe_triggered():
            raise FailsafeTriggered("Mouse failsafe triggered while typing.")
        if ch == "\n":
            press_key("Enter")
        elif ch == "\t":
            press_key("Tab")
        else:
            code = ord(ch)
            _send_key_input(vk=0, scan=code, flags=KEYEVENTF_UNICODE)
            _send_key_input(vk=0, scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        if delay > 0:
            time.sleep(delay)


def press_key(key: str) -> None:
    """Press a named key using real Windows keyboard input events."""
    vk = VIRTUAL_KEYS.get(str(key).strip())
    if vk is None:
        raise ValueError(f"Unsupported key for real keyboard input: {key}")
    _send_key_input(vk=vk, scan=0, flags=0)
    time.sleep(0.03)
    _send_key_input(vk=vk, scan=0, flags=KEYEVENTF_KEYUP)
