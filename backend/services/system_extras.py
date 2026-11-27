"""Process monitoring, Windows Start Menu app catalog, ping monitor, and push event store."""

from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROTECTED_PROCS = {"system", "idle", "registry", "smss", "csrss", "wininit", "services", "lsass", "svchost", "explorer"}


class PingMonitor:
    """Periodically measures TCP/ICMP latency to configured host."""

    def __init__(self, host: str = "1.1.1.1") -> None:
        self.host = host
        self._lock = threading.Lock()
        self._ms: float | None = None
        self._samples: list[float] = []
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while not self._stop:
            target = self.host.strip()
            if target:
                ms = self._probe(target)
                with self._lock:
                    self._ms = ms
                    if ms is not None:
                        self._samples.append(ms)
                        if len(self._samples) > 30:
                            self._samples.pop(0)
            time.sleep(5.0)

    @staticmethod
    def _probe(host: str) -> float | None:
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, 443), timeout=2.0):
                return round((time.perf_counter() - t0) * 1000.0, 1)
        except OSError:
            try:
                out = subprocess.check_output(
                    ["ping", "-n", "1", "-w", "1500", host],
                    text=True,
                    timeout=3,
                    creationflags=CREATE_NO_WINDOW,
                )
                m = re.search(r"time[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)
                if m:
                    return float(m.group(1))
            except Exception:
                pass
            return None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            avg = round(sum(self._samples) / len(self._samples), 1) if self._samples else None
            return {"host": self.host, "ms": self._ms, "avgMs": avg, "lossPct": 0 if self._ms is not None else 100}


def list_processes(top: int = 120) -> dict[str, Any]:
    """Group running processes by executable name matching PhoneBox ProcessMonitor."""
    groups: dict[str, dict[str, Any]] = {}
    total = 0
    num_cpus = max(1, psutil.cpu_count() or 1)
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
        info = p.info
        pid = info.get("pid", 0)
        if pid == 0:
            continue
        total += 1
        raw_name = info.get("name") or f"pid-{pid}"
        base = raw_name[:-4] if raw_name.lower().endswith(".exe") else raw_name
        key = base.lower()
        mem_mb = (info["memory_info"].rss / (1024 * 1024)) if info.get("memory_info") else 0.0
        cpu_pct = float(info.get("cpu_percent") or 0.0) / num_cpus

        entry = groups.get(key)
        if entry is None:
            entry = {
                "name": base,
                "title": base,
                "count": 0,
                "cpu": 0.0,
                "memMb": 0.0,
                "locked": key in PROTECTED_PROCS,
                "hasIcon": False,
            }
            groups[key] = entry
        entry["count"] += 1
        entry["cpu"] = round(entry["cpu"] + cpu_pct, 1)
        entry["memMb"] = round(entry["memMb"] + mem_mb, 1)

    sorted_groups = sorted(groups.values(), key=lambda g: (g["memMb"], g["cpu"]), reverse=True)[: max(1, min(300, top))]
    return {"total": total, "groupCount": len(groups), "groups": sorted_groups}


def process_detail(name: str) -> dict[str, Any]:
    """Return individual PIDs for a grouped process name."""
    target = name.lower().removesuffix(".exe")
    instances: list[dict[str, Any]] = []
    num_cpus = max(1, psutil.cpu_count() or 1)
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "create_time"]):
        info = p.info
        raw_name = (info.get("name") or "").lower().removesuffix(".exe")
        if raw_name != target:
            continue
        mem_mb = round((info["memory_info"].rss / (1024 * 1024)) if info.get("memory_info") else 0.0)
        cpu_pct = round(float(info.get("cpu_percent") or 0.0) / num_cpus, 1)
        instances.append(
            {
                "pid": info["pid"],
                "cpu": cpu_pct,
                "memMb": mem_mb,
                "startedAt": int((info.get("create_time") or time.time()) * 1000),
                "locked": target in PROTECTED_PROCS,
                "session": None,
                "window": None,
                "args": None,
            }
        )
    return {
        "name": name,
        "title": name,
        "locked": target in PROTECTED_PROCS,
        "instances": instances,
    }


def kill_process(name: str | None = None, pid: int | None = None) -> tuple[int, dict[str, Any]]:
    """Terminate a process by PID or all instances of a name (excluding protected OS processes)."""
    if pid is not None:
        try:
            p = psutil.Process(pid)
            pname = p.name().lower().removesuffix(".exe")
            if pname in PROTECTED_PROCS:
                return 409, {"killed": 0, "failed": 0, "error": "That process is protected"}
            p.terminate()
            return 200, {"killed": 1, "failed": 0, "error": None}
        except psutil.NoSuchProcess:
            return 409, {"killed": 0, "failed": 0, "error": "No such process"}
        except Exception as exc:
            return 409, {"killed": 0, "failed": 1, "error": str(exc)}

    if name:
        target = name.lower().removesuffix(".exe")
        if target in PROTECTED_PROCS:
            return 409, {"killed": 0, "failed": 0, "error": "That process is protected"}
        killed = 0
        failed = 0
        for p in psutil.process_iter(["pid", "name"]):
            if (p.info.get("name") or "").lower().removesuffix(".exe") == target:
                try:
                    p.terminate()
                    killed += 1
                except Exception:
                    failed += 1
        if killed == 0 and failed == 0:
            return 409, {"killed": 0, "failed": 0, "error": "No such process"}
        return 200, {"killed": killed, "failed": failed, "error": None}

    return 400, {"killed": 0, "failed": 0, "error": "Missing name or pid"}


def discover_windows_apps() -> list[dict[str, str]]:
    """Discover installed Start Menu apps (.lnk) plus built-in Windows utilities."""
    apps: dict[str, dict[str, str]] = {}
    builtins = [
        ("builtin-wt", "Terminal", "wt.exe"),
        ("builtin-notepad", "Notepad", "notepad.exe"),
        ("builtin-calc", "Calculator", "calc.exe"),
        ("builtin-explorer", "File Explorer", "explorer.exe"),
        ("builtin-taskmgr", "Task Manager", "taskmgr.exe"),
        ("builtin-settings", "Windows Settings", "ms-settings:"),
    ]
    for aid, label, path in builtins:
        apps[aid] = {"id": aid, "name": label, "target": path}

    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("AppData", "")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.strip()
            if not stem or any(skip in stem.lower() for skip in ("uninstall", "help", "readme", "documentation")):
                continue
            aid = f"lnk-{abs(hash(str(lnk))) % 10_000_000}"
            if stem.lower() not in {v["name"].lower() for v in apps.values()}:
                apps[aid] = {"id": aid, "name": stem, "target": str(lnk)}
            if len(apps) >= 80:
                break
    return sorted(apps.values(), key=lambda x: x["name"].lower())


def list_network_adapters() -> list[dict[str, Any]]:
    stats = psutil.net_if_stats()
    return [
        {"name": name, "description": name, "auto": True}
        for name, st in stats.items()
        if st.isup and "loopback" not in name.lower()
    ]


class PushStore:
    """In-memory webhook values and panel event queue."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._push_version = 1
        self._items: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def push_version(self) -> int:
        with self._lock:
            return self._push_version

    def emit(self, kind: str, data: Any = None) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            ev = {"seq": self._seq, "kind": kind, "data": data, "at": int(time.time() * 1000)}
            self._events.append(ev)
            if len(self._events) > 80:
                self._events.pop(0)
            return ev

    def events_since(self, since: int | None) -> list[dict[str, Any]]:
        if since is None:
            return []
        with self._lock:
            return [e for e in self._events if e["seq"] > since]

    def set_push(self, key: str, value: Any, ttl: float | None = None) -> int:
        now_ms = int(time.time() * 1000)
        exp = int(now_ms + ttl * 1000) if ttl and ttl > 0 else None
        with self._lock:
            self._items[key] = {"data": value, "at": now_ms, "expiresAt": exp}
            self._push_version += 1
            return self._push_version

    def delete_push(self, key: str | None = None) -> bool:
        with self._lock:
            if key is None:
                self._items.clear()
                self._push_version += 1
                return True
            if key in self._items:
                del self._items[key]
                self._push_version += 1
                return True
            return False

    def live_push(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self._lock:
            expired = [k for k, v in self._items.items() if v.get("expiresAt") and v["expiresAt"] <= now_ms]
            for k in expired:
                del self._items[k]
            if expired:
                self._push_version += 1
            return {"version": self._push_version, "items": dict(self._items)}
