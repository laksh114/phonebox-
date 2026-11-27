"""Real-time laptop telemetry matching PhoneBox's PcSnapshot schema (CPU, GPU, RAM, disks, network, temps)."""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any

import httpx
import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _detect_cpu_name() -> str:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)",
            ],
            text=True,
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        if out:
            return out
    except Exception:
        pass
    return platform.processor() or "Unknown CPU"


def _detect_gpu_name() -> str:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_VideoController | Select-Object -First 1 -ExpandProperty Name)",
            ],
            text=True,
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        if out:
            return out
    except Exception:
        pass
    return "Integrated / Unknown GPU"


def _infer_vendor(name: str) -> str:
    lower = name.lower()
    if "nvidia" in lower or "geforce" in lower or "rtx" in lower or "gtx" in lower:
        return "nvidia"
    if "amd" in lower or "radeon" in lower or "vega" in lower:
        return "amd"
    if "intel" in lower or "uhd" in lower or "iris" in lower or "arc" in lower:
        return "intel"
    return "unknown"


def _probe_nvidia() -> dict[str, Any] | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,temperature.gpu,power.draw,power.limit,memory.used,memory.total,fan.speed,clocks.gr,clocks.mem,driver_version",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=2,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        if not out:
            return None
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) < 11:
            return None

        def fnum(idx: int) -> float | None:
            try:
                v = parts[idx]
                return None if v in ("", "[N/A]", "N/A") else float(v)
            except Exception:
                return None

        vram_used = fnum(5)
        vram_total = fnum(6)
        return {
            "name": parts[0],
            "util": fnum(1),
            "temp": fnum(2),
            "power": fnum(3),
            "powerLimit": fnum(4),
            "vramUsed": round(vram_used / 1024.0, 2) if vram_used is not None else None,
            "vramTotal": round(vram_total / 1024.0, 2) if vram_total is not None else None,
            "fan": fnum(7),
            "clock": fnum(8),
            "memClock": fnum(9),
            "driver": parts[10] if parts[10] not in ("", "[N/A]") else None,
            "vendor": "nvidia",
            "source": "nvidia-smi",
            "integrated": False,
        }
    except Exception:
        return None


def _walk_lhm_json(
    node: dict[str, Any],
    cpu_temps: list[float],
    cpu_powers: list[float],
    gpu_temps: list[float],
    gpu_loads: list[float],
) -> None:
    text = str(node.get("Text", "")).lower()
    val_str = str(node.get("Value", ""))
    sensor_type = str(node.get("Type", "")).lower()
    node_id = str(node.get("id", "")).lower()

    m = re.search(r"(-?\d+(?:\.\d+)?)", val_str)
    num = float(m.group(1)) if m else None

    if num is not None:
        is_gpu = "gpu" in node_id or "radeon" in text or "geforce" in text or "gpu" in text
        if sensor_type == "temperature" or "°c" in val_str.lower():
            if is_gpu:
                gpu_temps.append(num)
            elif any(k in text for k in ("cpu", "tctl", "tdie", "package", "core")):
                cpu_temps.append(num)
        elif sensor_type == "power" and "package" in text and not is_gpu:
            cpu_powers.append(num)
        elif sensor_type == "load" and is_gpu and "core" in text:
            gpu_loads.append(num)

    for child in node.get("Children", []) or []:
        _walk_lhm_json(child, cpu_temps, cpu_powers, gpu_temps, gpu_loads)


def _probe_lhm_http(port: int = 8085) -> dict[str, Any] | None:
    try:
        resp = httpx.get(f"http://127.0.0.1:{port}/data.json", timeout=0.8)
        if resp.status_code != 200:
            return None
        data = resp.json()
        cpu_temps: list[float] = []
        cpu_powers: list[float] = []
        gpu_temps: list[float] = []
        gpu_loads: list[float] = []
        _walk_lhm_json(data, cpu_temps, cpu_powers, gpu_temps, gpu_loads)
        return {
            "cpu_temp": round(max(cpu_temps), 1) if cpu_temps else None,
            "cpu_power": round(max(cpu_powers), 1) if cpu_powers else None,
            "gpu_temp": round(max(gpu_temps), 1) if gpu_temps else None,
            "gpu_util": round(max(gpu_loads), 1) if gpu_loads else None,
            "source": "LibreHardwareMonitor",
        }
    except Exception:
        return None


def _probe_wmi_sensors() -> dict[str, Any] | None:
    try:
        import pythoncom  # type: ignore
        import wmi  # type: ignore

        pythoncom.CoInitialize()
        try:
            for ns_name in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
                try:
                    client = wmi.WMI(namespace=ns_name)
                    sensors = client.Sensor()
                except Exception:
                    continue

                cpu_temps: list[float] = []
                cpu_powers: list[float] = []
                gpu_temps: list[float] = []
                gpu_loads: list[float] = []
                for s in sensors:
                    stype = str(getattr(s, "SensorType", "")).lower()
                    name = str(getattr(s, "Name", "")).lower()
                    parent = str(getattr(s, "Parent", "")).lower()
                    val = getattr(s, "Value", None)
                    if val is None:
                        continue
                    fval = float(val)
                    is_gpu = "gpu" in parent or "gpu" in name
                    if stype == "temperature":
                        if is_gpu:
                            gpu_temps.append(fval)
                        elif any(k in name or k in parent for k in ("cpu", "tctl", "tdie", "package", "core")):
                            cpu_temps.append(fval)
                    elif stype == "power" and "package" in name and not is_gpu:
                        cpu_powers.append(fval)
                    elif stype == "load" and is_gpu and "core" in name:
                        gpu_loads.append(fval)

                if cpu_temps or gpu_temps or gpu_loads:
                    return {
                        "cpu_temp": round(max(cpu_temps), 1) if cpu_temps else None,
                        "cpu_power": round(max(cpu_powers), 1) if cpu_powers else None,
                        "gpu_temp": round(max(gpu_temps), 1) if gpu_temps else None,
                        "gpu_util": round(max(gpu_loads), 1) if gpu_loads else None,
                        "source": "LibreHardwareMonitor" if "Libre" in ns_name else "OpenHardwareMonitor",
                    }

            try:
                acpi = wmi.WMI(namespace="root\\wmi")
                zones = acpi.MSAcpi_ThermalZoneTemperature()
                temps = [
                    round((float(z.CurrentTemperature) / 10.0) - 273.15, 1)
                    for z in zones
                    if getattr(z, "CurrentTemperature", None)
                ]
                valid = [t for t in temps if 5.0 < t < 125.0]
                if valid:
                    return {
                        "cpu_temp": round(max(valid), 1),
                        "cpu_power": None,
                        "gpu_temp": None,
                        "gpu_util": None,
                        "source": "Windows ACPI",
                    }
            except Exception:
                pass
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        pass
    return None


def _probe_windows_gpu_util() -> float | None:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$s = Get-Counter '\\GPU Engine(*)\\Utilization Percentage' -ErrorAction SilentlyContinue; "
                "if ($s) { [math]::Round(($s.CounterSamples | Where-Object { $_.InstanceName -like '*engtype_3D*' } | Measure-Object CookedValue -Sum).Sum, 1) }",
            ],
            text=True,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        if out:
            return min(100.0, max(0.0, float(out)))
    except Exception:
        pass
    return None


def _read_disks() -> list[dict[str, Any]]:
    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts.lower() or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            name = part.device.rstrip("\\") or part.mountpoint
            disks.append(
                {
                    "name": name,
                    "usedGb": round(usage.used / (1024**3), 1),
                    "totalGb": round(usage.total / (1024**3), 1),
                }
            )
        except OSError:
            continue
    return disks


class TelemetryCollector:
    """Maintains PhoneBox-compatible PC snapshots and background hardware sensor polling."""

    def __init__(self, lhm_port: int = 8085) -> None:
        self.cpu_name = _detect_cpu_name()
        self.gpu_name = _detect_gpu_name()
        self.lhm_port = lhm_port
        self._run_id = uuid.uuid4().hex
        self._seq = 0
        self._last_net = psutil.net_io_counters()
        self._last_net_ts = time.monotonic()
        self._disks = _read_disks()
        self._disks_ts = time.monotonic()

        self._sensor_lock = threading.Lock()
        self._cpu_temp: float | None = None
        self._cpu_power: float | None = None
        self._gpu_info: dict[str, Any] = {
            "name": self.gpu_name,
            "util": None,
            "temp": None,
            "vendor": _infer_vendor(self.gpu_name),
            "source": "windows",
            "integrated": "nvidia" not in _infer_vendor(self.gpu_name),
        }
        self._lhm_status = "checking"

        psutil.cpu_percent(interval=None)
        self._stop = False
        self._thread = threading.Thread(target=self._sensor_loop, daemon=True)
        self._thread.start()

    def _sensor_loop(self) -> None:
        while not self._stop:
            lhm = _probe_lhm_http(self.lhm_port) or _probe_wmi_sensors()
            nv = _probe_nvidia()

            cpu_t = lhm["cpu_temp"] if lhm else None
            cpu_p = lhm["cpu_power"] if lhm else None
            lhm_connected = bool(lhm and "HardwareMonitor" in str(lhm.get("source", "")))

            if nv:
                gpu_info = nv
            else:
                util = lhm["gpu_util"] if (lhm and lhm.get("gpu_util") is not None) else _probe_windows_gpu_util()
                temp = lhm["gpu_temp"] if lhm else None
                gpu_info = {
                    "name": self.gpu_name,
                    "util": util,
                    "temp": temp,
                    "vendor": _infer_vendor(self.gpu_name),
                    "source": (lhm["source"] if lhm and temp is not None else "windows"),
                    "integrated": _infer_vendor(self.gpu_name) != "nvidia",
                }

            with self._sensor_lock:
                self._cpu_temp = cpu_t
                self._cpu_power = cpu_p
                self._gpu_info = gpu_info
                self._lhm_status = "connected" if lhm_connected else "unavailable"

            time.sleep(2.0)

    @property
    def lhm_status(self) -> str:
        with self._sensor_lock:
            return self._lhm_status

    def pc_snapshot(self) -> dict[str, Any]:
        """Return PhoneBox PcSnapshot JSON object."""
        now = time.monotonic()
        cpu = round(float(psutil.cpu_percent(interval=None)), 1)
        mem = psutil.virtual_memory()

        net_now = psutil.net_io_counters()
        dt = max(0.1, now - self._last_net_ts)
        down_bps = max(0.0, round((net_now.bytes_recv - self._last_net.bytes_recv) / dt))
        up_bps = max(0.0, round((net_now.bytes_sent - self._last_net.bytes_sent) / dt))
        self._last_net = net_now
        self._last_net_ts = now

        if now - self._disks_ts > 15.0:
            self._disks = _read_disks()
            self._disks_ts = now

        with self._sensor_lock:
            cpu_temp = self._cpu_temp
            cpu_power = self._cpu_power
            gpu = dict(self._gpu_info)

        self._seq += 1
        return {
            "cpu": cpu,
            "cpuTemp": cpu_temp,
            "cpuName": self.cpu_name,
            "cpuPower": cpu_power,
            "ramUsedGb": round(mem.used / (1024**3), 1),
            "ramTotalGb": round(mem.total / (1024**3), 1),
            "gpu": gpu,
            "gpus": [gpu],
            "netDownBps": down_bps,
            "netUpBps": up_bps,
            "disks": self._disks,
            "uptimeSec": int(time.time() - psutil.boot_time()),
            "seq": self._seq,
            "runId": self._run_id,
        }
