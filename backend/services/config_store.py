"""Configuration store matching PhoneBox's JSONC defaults, template expansion, and public projection."""

from __future__ import annotations

import copy
import json
import os
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any

from backend.config import BASE_DIR, PORT

AGENT_ASSETS = BASE_DIR / "agent_assets"
DATA_DIR = Path(tempfile.gettempdir()) / "phonebox_data" if os.environ.get("VERCEL") else (BASE_DIR / "data")
CONFIG_PATH = DATA_DIR / "config.json"


def _strip_jsonc_comments(raw: str) -> str:
    """Remove // line comments outside JSON string literals."""
    out: list[str] = []
    in_str = False
    escape = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
        else:
            if ch == '"':
                in_str = True
                out.append(ch)
                i += 1
            elif ch == "/" and i + 1 < n and raw[i + 1] == "/":
                while i < n and raw[i] != "\n":
                    i += 1
            else:
                out.append(ch)
                i += 1
    return "".join(out)


def load_catalog() -> dict[str, Any]:
    """Load PhoneBox widgets.json and templates.json catalog."""
    widgets = json.loads((AGENT_ASSETS / "widgets.json").read_text(encoding="utf-8"))
    templates = json.loads((AGENT_ASSETS / "templates.json").read_text(encoding="utf-8"))
    return {"cols": 12, "rows": 6, "maxRows": 18, "widgets": widgets, "templates": templates}


def _expand_pages(pages: list[dict[str, Any]], templates_by_id: dict[str, Any]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for idx, page in enumerate(pages):
        tmpl_id = page.get("template")
        if tmpl_id and tmpl_id in templates_by_id and not page.get("widgets"):
            tmpl = templates_by_id[tmpl_id]
            seen: dict[str, int] = {}
            widgets: list[dict[str, Any]] = []
            for w in tmpl.get("widgets", []):
                wcopy = copy.deepcopy(w)
                wtype = wcopy["type"]
                n = seen[wtype] = seen.get(wtype, 0) + 1
                wcopy["id"] = wtype if n == 1 else f"{wtype}-{n}"
                widgets.append(wcopy)
            expanded.append(
                {
                    "id": page.get("id") or tmpl["id"],
                    "title": page.get("title") or tmpl["title"],
                    "icon": page.get("icon") or tmpl["icon"],
                    "enabled": page.get("enabled", True),
                    "idleSec": page.get("idleSec"),
                    "appearance": page.get("appearance"),
                    "widgets": widgets,
                }
            )
        else:
            pcopy = copy.deepcopy(page)
            pcopy.setdefault("id", f"page-{idx + 1}")
            pcopy.setdefault("title", "Page")
            pcopy.setdefault("enabled", True)
            seen = {}
            for w in pcopy.get("widgets", []):
                if not w.get("id"):
                    wtype = w.get("type", "widget")
                    n = seen[wtype] = seen.get(wtype, 0) + 1
                    w["id"] = wtype if n == 1 else f"{wtype}-{n}"
            expanded.append(pcopy)
    return expanded


class ConfigStore:
    """Thread-safe JSON config persistence with optimistic version concurrency."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._version = 1
        self._catalog = load_catalog()
        self._config = self._load_or_init()

    def _load_or_init(self) -> dict[str, Any]:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        defaults_raw = (AGENT_ASSETS / "config.default.json").read_text(encoding="utf-8")
        defaults = json.loads(_strip_jsonc_comments(defaults_raw))

        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg = {**defaults, **saved}
                else:
                    cfg = defaults
            except Exception:
                cfg = defaults
        else:
            cfg = defaults

        templates_by_id = {t["id"]: t for t in self._catalog["templates"]}
        cfg["pages"] = _expand_pages(cfg.get("pages", []), templates_by_id)

        lan = cfg.setdefault("lan", {})
        lan.setdefault("enabled", True)
        lan.setdefault("port", PORT)
        if not lan.get("token"):
            lan["token"] = secrets.token_urlsafe(18)
        if not lan.get("webhookToken"):
            lan["webhookToken"] = secrets.token_urlsafe(18)

        cfg.setdefault("controls", {})
        cfg["controls"].setdefault("actions", [])
        cfg["controls"].setdefault("profiles", [])
        cfg.setdefault("rules", [])
        cfg.setdefault("phones", [])
        cfg.setdefault("calendars", [])

        if not self.path.exists():
            self.path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        return cfg

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def catalog(self) -> dict[str, Any]:
        return self._catalog

    def get(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._config)

    def save(self, new_cfg: dict[str, Any], expected_version: int | None = None) -> tuple[bool, str | None]:
        with self._lock:
            if expected_version is not None and expected_version != self._version:
                return False, "The settings were changed in another tab or window after this one loaded them."
            templates_by_id = {t["id"]: t for t in self._catalog["templates"]}
            merged = copy.deepcopy(new_cfg)
            merged["pages"] = _expand_pages(merged.get("pages", []), templates_by_id)

            lan = merged.setdefault("lan", {})
            if not lan.get("token"):
                lan["token"] = self._config.get("lan", {}).get("token") or secrets.token_urlsafe(18)
            if not lan.get("webhookToken"):
                lan["webhookToken"] = self._config.get("lan", {}).get("webhookToken") or secrets.token_urlsafe(18)

            self._config = merged
            self._version += 1
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._config, indent=2, ensure_ascii=False), encoding="utf-8")
            return True, None

    def touch(self) -> int:
        with self._lock:
            self._version += 1
            return self._version

    def to_public(self) -> dict[str, Any]:
        """Project config for the phone panel (omitting sensitive shell commands and tokens)."""
        c = self.get()
        shortcuts_raw = c.get("shortcuts", [])
        shortcut_ids = {s.get("id") for s in shortcuts_raw if s.get("id")}
        public_shortcuts = []
        for s in shortcuts_raw:
            cmd = str(s.get("cmd") or "")
            lp = s.get("longPress")
            public_shortcuts.append(
                {
                    "id": s.get("id"),
                    "label": s.get("label"),
                    "icon": s.get("icon"),
                    "color": s.get("color"),
                    "iconSize": s.get("iconSize"),
                    "toggle": bool(s.get("toggle")) or cmd == "builtin:mute",
                    "cycle": cmd == "builtin:cycle" and bool(s.get("cycle")),
                    "hold": bool(lp and lp != s.get("id") and lp in shortcut_ids),
                    "iconRev": s.get("iconRev"),
                    "iconUpload": s.get("iconUpload") is True,
                }
            )

        public_pages = []
        for p in c.get("pages", []):
            public_pages.append(
                {
                    "id": p.get("id"),
                    "title": p.get("title"),
                    "icon": p.get("icon"),
                    "enabled": p.get("enabled", True) is not False,
                    "idleSec": p.get("idleSec"),
                    "appearance": p.get("appearance"),
                    "photoBg": None,
                    "widgets": [
                        {
                            "id": w.get("id"),
                            "type": w.get("type"),
                            "x": w.get("x"),
                            "y": w.get("y"),
                            "w": w.get("w"),
                            "h": w.get("h"),
                            "appearance": w.get("appearance"),
                            "options": (
                                {k: v for k, v in (w.get("options") or {}).items() if k in ("title", "interval")}
                                if w.get("type") == "command"
                                else (w.get("options") or None)
                            ),
                        }
                        for w in p.get("widgets", [])
                    ],
                }
            )

        return {
            "weather": c.get("weather"),
            "codexBar": c.get("codexBar"),
            "night": c.get("night"),
            "display": c.get("display"),
            "homePage": c.get("homePage"),
            "wallpaperRev": c.get("wallpaperRev"),
            "pages": public_pages,
            "shortcuts": public_shortcuts,
            "rules": [
                {"id": r.get("id"), "name": r.get("name"), "enabled": r.get("enabled", True), "when": r.get("when")}
                for r in c.get("rules", [])
            ],
            "charge": {
                "enabled": bool(c.get("charge", {}).get("enabled")),
                "min": c.get("charge", {}).get("min", 50),
                "max": c.get("charge", {}).get("max", 80),
            },
        }
