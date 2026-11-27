"""ADB (Android Debug Bridge) manager for one-time USB Debugging setup and auto-tunneling."""

from __future__ import annotations

import re
import subprocess
from dataclasses import asdict, dataclass

from backend.config import PORT, find_adb_executable

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class AdbDevice:
    serial: str
    state: str
    model: str
    device_name: str
    transport_id: str | None = None
    reverse_active: bool = False


def _run_adb(args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    adb = find_adb_executable()
    if not adb:
        return 127, "", "adb executable not found"
    try:
        proc = subprocess.run(
            [adb, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "adb command timed out"
    except OSError as exc:
        return 1, "", str(exc)


def _parse_kv_token(tokens: list[str], prefix: str) -> str:
    for token in tokens:
        if token.startswith(prefix):
            return token[len(prefix) :].replace("_", " ")
    return ""


def _is_reverse_active(serial: str, port: int) -> bool:
    code, out, _ = _run_adb(["-s", serial, "reverse", "--list"])
    if code != 0:
        return False
    target = f"tcp:{port}"
    return any(target in line for line in out.splitlines())


def list_devices(port: int = PORT) -> dict:
    """Return ADB availability and connected USB/wireless Android devices."""
    adb = find_adb_executable()
    if not adb:
        return {"adb_available": False, "adb_path": None, "devices": []}

    code, out, err = _run_adb(["devices", "-l"])
    if code != 0:
        return {
            "adb_available": True,
            "adb_path": adb,
            "error": err or "Failed to query adb devices",
            "devices": [],
        }

    devices: list[AdbDevice] = []
    for raw_line in out.splitlines()[1:]:
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        meta = parts[2:]
        model = _parse_kv_token(meta, "model:") or "Android Device"
        dev_name = _parse_kv_token(meta, "device:") or serial
        transport = _parse_kv_token(meta, "transport_id:") or None
        reverse_ok = _is_reverse_active(serial, port) if state == "device" else False
        devices.append(
            AdbDevice(
                serial=serial,
                state=state,
                model=model,
                device_name=dev_name,
                transport_id=transport,
                reverse_active=reverse_ok,
            )
        )

    return {
        "adb_available": True,
        "adb_path": adb,
        "devices": [asdict(d) for d in devices],
    }


def ensure_reverse_tunnel(serial: str | None = None, port: int = PORT) -> dict:
    """Bind phone localhost:<port> to laptop localhost:<port> over USB."""
    info = list_devices(port)
    if not info["adb_available"]:
        return {"ok": False, "message": "ADB is not installed on this laptop."}

    ready = [d for d in info["devices"] if d["state"] == "device"]
    if not ready:
        unauth = [d for d in info["devices"] if d["state"] == "unauthorized"]
        if unauth:
            return {
                "ok": False,
                "message": "Phone detected via USB, but waiting for you to tap 'Allow USB debugging' on your phone.",
            }
        return {"ok": False, "message": "No USB-debugging Android device connected."}

    target_serial = serial or ready[0]["serial"]
    code, out, err = _run_adb(
        ["-s", target_serial, "reverse", f"tcp:{port}", f"tcp:{port}"]
    )
    if code != 0:
        return {"ok": False, "serial": target_serial, "message": err or out or "adb reverse failed"}

    return {
        "ok": True,
        "serial": target_serial,
        "url": f"http://localhost:{port}",
        "message": f"USB tunnel active on {target_serial} -> http://localhost:{port}",
    }


def open_on_phone(serial: str | None = None, port: int = PORT) -> dict:
    """Ensure USB reverse tunnel is active and open PulseLink in the phone's browser."""
    tunnel = ensure_reverse_tunnel(serial=serial, port=port)
    if not tunnel["ok"]:
        return tunnel

    target_serial = tunnel["serial"]
    url = f"http://localhost:{port}/?transport=usb"
    code, out, err = _run_adb(
        [
            "-s",
            target_serial,
            "shell",
            "am",
            "start",
            "-a",
            "android.intent.action.VIEW",
            "-d",
            url,
        ]
    )
    if code != 0:
        return {"ok": False, "serial": target_serial, "message": err or out or "Failed to launch browser"}

    return {
        "ok": True,
        "serial": target_serial,
        "url": url,
        "message": f"Opened {url} on {target_serial}",
    }


def enable_wireless_adb(serial: str | None = None, tcp_port: int = 5555) -> dict:
    """Switch a USB-connected device to wireless ADB TCP/IP mode."""
    info = list_devices()
    ready = [d for d in info["devices"] if d["state"] == "device"]
    if not ready:
        return {"ok": False, "message": "Connect phone via USB first to enable wireless ADB."}

    target_serial = serial or ready[0]["serial"]
    code, _, err = _run_adb(["-s", target_serial, "tcpip", str(tcp_port)])
    if code != 0:
        return {"ok": False, "message": err or "Failed to enable tcpip mode"}

    _, route_out, _ = _run_adb(["-s", target_serial, "shell", "ip", "route"])
    ip_match = re.search(r"src\s+(\d+\.\d+\.\d+\.\d+)", route_out)
    phone_ip = ip_match.group(1) if ip_match else None
    return {
        "ok": True,
        "serial": target_serial,
        "phone_ip": phone_ip,
        "tcp_port": tcp_port,
        "message": (
            f"Wireless ADB enabled on {phone_ip}:{tcp_port}"
            if phone_ip
            else f"Wireless ADB enabled on port {tcp_port}"
        ),
    }
