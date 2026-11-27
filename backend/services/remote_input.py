"""Laptop screen capture, mouse/trackpad/keyboard injection, and system shortcut execution."""

from __future__ import annotations

import ctypes
import io
import math
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Any

from PIL import Image, ImageDraw, ImageGrab

from backend.services.audio_control import set_master_volume

if sys.platform == "win32":
    import mss
    import pyautogui

    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0
else:
    mss = None
    pyautogui = None

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170

KEY_ALIASES = {
    "esc": "escape",
    "return": "enter",
    "win": "winleft",
    "super": "winleft",
    "ctrl": "ctrlleft",
    "alt": "altleft",
    "shift": "shiftleft",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
}

ALLOWED_KEYS = {
    "escape", "enter", "tab", "backspace", "delete", "space", "home", "end",
    "pageup", "pagedown", "up", "down", "left", "right",
    "winleft", "ctrlleft", "altleft", "shiftleft",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    *[chr(c) for c in range(ord("a"), ord("z") + 1)],
    *[str(d) for d in range(10)],
}


def _locked_placeholder_jpeg(width: int = 960, height: int = 540) -> bytes:
    img = Image.new("RGB", (width, height), (12, 16, 24))
    draw = ImageDraw.Draw(img)
    draw.rectangle([24, 24, width - 24, height - 24], outline=(45, 212, 191), width=2)
    draw.text((48, height // 2 - 20), "Laptop screen is locked or running in cloud preview mode", fill=(238, 242, 246))
    draw.text((48, height // 2 + 12), "Run start-phonebox.ps1 locally on Windows for live desktop streaming.", fill=(148, 163, 184))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def capture_screen_jpeg(quality: int = 62, max_width: int = 1280) -> tuple[bytes, int, int]:
    """Capture the primary laptop monitor as compressed JPEG bytes and return (bytes, width, height)."""
    img: Image.Image | None = None
    if mss is not None:
        try:
            with mss.MSS() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(monitor)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            img = None
    if img is None and sys.platform == "win32":
        try:
            img = ImageGrab.grab()
        except Exception:
            img = None

    if img is None:
        return _locked_placeholder_jpeg(), 960, 540

    orig_w, orig_h = img.size
    if orig_w > max_width:
        new_h = max(1, int(orig_h * (max_width / orig_w)))
        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(20, min(95, quality)), optimize=False)
    return buf.getvalue(), orig_w, orig_h


def _clamp_int(val: Any, limit: int) -> int:
    try:
        num = float(val)
        if not math.isfinite(num) or not (-1e6 < num < 1e6):
            return 0
        return max(-limit, min(limit, round(num)))
    except (TypeError, ValueError):
        return 0


def _norm_coord(val: Any) -> float | None:
    try:
        num = float(val)
        if not math.isfinite(num):
            return None
        return max(0.0, min(1.0, num))
    except (TypeError, ValueError):
        return None


def execute_trackpad(msg: dict[str, Any]) -> None:
    """Execute a PhoneBox trackpad or remote-screen input message."""
    if pyautogui is None:
        return
    action = str(msg.get("type") or msg.get("action") or "").lower()
    if not action:
        return

    if action == "move":
        dx = _clamp_int(msg.get("dx"), 500)
        dy = _clamp_int(msg.get("dy"), 500)
        if dx or dy:
            pyautogui.moveRel(dx, dy)
    elif action == "click":
        pyautogui.click()
    elif action == "doubleclick":
        pyautogui.doubleClick()
    elif action in ("mousedown", "down"):
        pyautogui.mouseDown()
    elif action in ("mouseup", "up"):
        pyautogui.mouseUp()
    elif action == "rightclick":
        pyautogui.rightClick()
    elif action == "scroll":
        delta = _clamp_int(msg.get("delta") if msg.get("delta") is not None else msg.get("dy"), 1000)
        hdelta = _clamp_int(msg.get("dx"), 1000)
        if delta:
            clicks = int(delta / 3) if abs(delta) >= 3 else (1 if delta > 0 else -1)
            pyautogui.scroll(-clicks)
        if hdelta and hasattr(pyautogui, "hscroll"):
            hclicks = int(hdelta / 3) if abs(hdelta) >= 3 else (1 if hdelta > 0 else -1)
            pyautogui.hscroll(hclicks)
    elif action == "hscroll":
        hdelta = _clamp_int(msg.get("delta") if msg.get("delta") is not None else msg.get("dx"), 1000)
        if hdelta and hasattr(pyautogui, "hscroll"):
            hclicks = int(hdelta / 3) if abs(hdelta) >= 3 else (1 if hdelta > 0 else -1)
            pyautogui.hscroll(hclicks)
    elif action in ("tap", "screen_click", "screen_rightclick", "screen_doubleclick", "screen_move"):
        nx = _norm_coord(msg.get("nx"))
        ny = _norm_coord(msg.get("ny"))
        if nx is not None and ny is not None:
            sw, sh = pyautogui.size()
            x = max(0, min(sw - 1, round(nx * sw)))
            y = max(0, min(sh - 1, round(ny * sh)))
            pyautogui.moveTo(x, y)
            if action == "screen_rightclick":
                pyautogui.rightClick()
            elif action == "screen_doubleclick":
                pyautogui.doubleClick()
            elif action in ("tap", "screen_click"):
                pyautogui.click()
    elif action == "type":
        text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(msg.get("text") or ""))[:500]
        if text:
            pyautogui.write(text, interval=0.01)
    elif action == "key":
        raw_key = str(msg.get("key") or "").lower().strip()
        mapped = KEY_ALIASES.get(raw_key, raw_key)
        if mapped in ALLOWED_KEYS:
            pyautogui.press(mapped)
    elif action == "hotkey":
        keys = msg.get("keys")
        if isinstance(keys, list) and 1 <= len(keys) <= 4:
            mapped = [KEY_ALIASES.get(str(k).lower().strip(), str(k).lower().strip()) for k in keys]
            if all(k in ALLOWED_KEYS for k in mapped):
                pyautogui.hotkey(*mapped)


def type_text(text: str) -> None:
    """Type dictated or remote text onto the active laptop window."""
    if pyautogui is None:
        return
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text)[:1000]
    if cleaned:
        pyautogui.write(cleaned, interval=0.01)


def send_hotkey_combo(combo: str) -> None:
    """Send a '+' separated combo like 'Ctrl+Alt+H' or 'Alt+Tab'."""
    if pyautogui is None:
        return
    parts = [KEY_ALIASES.get(p.strip().lower(), p.strip().lower()) for p in combo.split("+") if p.strip()]
    if parts:
        pyautogui.hotkey(*parts)


def lock_workstation() -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.LockWorkStation()


def monitor_off() -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)


def show_desktop() -> None:
    if pyautogui is not None:
        pyautogui.hotkey("winleft", "d")


def set_display_brightness(level: int) -> bool:
    """Set primary laptop panel brightness (0-100) via WMI."""
    val = max(0, min(100, int(level)))
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {val})",
            ],
            capture_output=True,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        return True
    except Exception:
        return False


def get_display_brightness() -> int | None:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1 -ExpandProperty CurrentBrightness)",
            ],
            text=True,
            timeout=2,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def run_shortcut_entry(shortcut: dict[str, Any]) -> tuple[bool, str | None]:
    """Execute a PhoneBox shortcut configuration entry."""
    cmd = str(shortcut.get("cmd") or "").strip()
    args = str(shortcut.get("args") or "").strip()
    if not cmd:
        return False, "No command configured"

    if cmd == "builtin:mute":
        set_master_volume(op="mute")
        return True, None
    if cmd == "builtin:lock":
        lock_workstation()
        return True, None
    if cmd == "builtin:monitor-off":
        monitor_off()
        return True, None
    if cmd == "builtin:desktop":
        show_desktop()
        return True, None
    if cmd == "builtin:keys":
        combo = str(shortcut.get("keys") or args or "")
        send_hotkey_combo(combo)
        return True, None
    if cmd == "builtin:text":
        type_text(str(shortcut.get("text") or args or ""))
        return True, None

    try:
        if cmd.startswith(("http://", "https://", "ms-", "shell:")):
            os.startfile(cmd)  # type: ignore[attr-defined]
            return True, None
        cmd_args = shlex.split(args, posix=False) if args else []
        subprocess.Popen([cmd, *cmd_args], creationflags=CREATE_NO_WINDOW)
        return True, None
    except Exception as exc:
        return False, str(exc)
