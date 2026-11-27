"""Configuration, networking, and pairing security helpers for PulseLink."""

from __future__ import annotations

import os
import secrets
import shutil
import socket
from pathlib import Path

PORT = int(os.environ.get("PULSELINK_PORT", "8765"))
HOST = os.environ.get("PULSELINK_HOST", "0.0.0.0")
BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"


def generate_pairing_pin() -> str:
    """Return a 6-digit numeric pairing PIN for Wi-Fi clients."""
    env_pin = os.environ.get("PULSELINK_PIN", "").strip()
    if env_pin.isdigit() and len(env_pin) >= 4:
        return env_pin
    return f"{secrets.randbelow(900000) + 100000}"


PAIRING_PIN = generate_pairing_pin()


def get_lan_ip() -> str:
    """Best-effort detection of the laptop's active Wi-Fi/LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.5)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def find_adb_executable() -> str | None:
    """Locate adb.exe on PATH or in standard Android SDK / WinGet locations."""
    found = shutil.which("adb")
    if found:
        return found

    candidates = [
        Path.home()
        / "AppData/Local/Microsoft/WinGet/Packages/Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe/platform-tools/adb.exe",
        Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe",
        Path("C:/platform-tools/adb.exe"),
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    return None
