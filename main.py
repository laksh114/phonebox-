"""PhoneBox Web Agent — FastAPI server with USB/Wi-Fi security gates, screen mirror, and system controls."""

from __future__ import annotations

import asyncio
import io
import json
import os
import platform
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from backend.config import BASE_DIR, HOST, PORT, find_adb_executable, get_lan_ip
from backend.services.adb_manager import (
    enable_wireless_adb,
    ensure_reverse_tunnel,
    list_devices,
    open_on_phone,
)
from backend.services.audio_control import (
    control_audio_target,
    get_audio_deck_snapshot,
    get_master_audio,
    media_transport,
    set_master_volume,
)
from backend.services.config_store import AGENT_ASSETS, CONFIG_PATH, ConfigStore
from backend.services.remote_input import (
    capture_screen_jpeg,
    execute_trackpad,
    get_display_brightness,
    lock_workstation,
    monitor_off,
    run_shortcut_entry,
    set_display_brightness,
    show_desktop,
    type_text,
)
from backend.services.system_extras import (
    PingMonitor,
    PushStore,
    discover_windows_apps,
    kill_process,
    list_network_adapters,
    list_processes,
    process_detail,
)
from backend.services.telemetry import TelemetryCollector

WWW_DIR = BASE_DIR / "www"
VERSION = "0.6.2-py"
AUTH_COOKIE = "pb_auth"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}

ADMIN_PREFIXES = (
    "/api/settings",
    "/api/catalog",
    "/api/info",
    "/api/lan",
    "/api/pair",
    "/api/adb",
    "/api/phone/open",
    "/api/shortcuts/test",
    "/api/rules",
    "/api/latency",
    "/api/update",
    "/api/network",
)

PUBLIC_NO_AUTH = {"/favicon.ico", "/pair", "/pair/", "/api/pair/claim"}

config_store = ConfigStore()
telemetry = TelemetryCollector(lhm_port=int(config_store.get().get("libreHardwareMonitorPort", 8085)))
ping_mon = PingMonitor(host=str(config_store.get().get("ping", {}).get("host", "1.1.1.1")))
push_store = PushStore()

_apps_cache: list[dict[str, str]] = []
_apps_cache_ts = 0.0
_phones_seen: dict[str, dict[str, Any]] = {}
_toggles: dict[str, bool] = {}
_pair_state: dict[str, Any] = {"attempt": 0, "claims": 0, "expiresAt": 0, "code": None}
_adb_last_devices: list[dict[str, Any]] = []


def _is_loopback(host: str | None) -> bool:
    return (host or "") in LOOPBACK_HOSTS


def _is_vercel() -> bool:
    """True when running inside any Vercel serverless runtime.

    PHONEBOX_CLOUD=1 is explicitly set in vercel.json and is 100% reliable.
    The VERCEL_* vars are fallbacks for other Vercel runtimes.
    """
    return bool(
        os.environ.get("PHONEBOX_CLOUD")   # set explicitly in vercel.json — most reliable
        or os.environ.get("VERCEL")
        or os.environ.get("VERCEL_ENV")
        or os.environ.get("VERCEL_REGION")
        or os.environ.get("VERCEL_URL")
    )


def _lan_token() -> str:
    return str(config_store.get().get("lan", {}).get("token") or "")


def _lan_enabled() -> bool:
    return bool(config_store.get().get("lan", {}).get("enabled", True))


def _origin_allowed(origin: str | None, host_header: str | None) -> bool:
    if not origin:
        return True
    try:
        parsed_origin = urlparse(origin)
        o_host = (parsed_origin.hostname or "").lower()
        req_host = (host_header or "").split(":")[0].lower()
        if not o_host:
            return False
        if o_host in ("127.0.0.1", "localhost", "::1") and req_host in ("127.0.0.1", "localhost", "::1", "testclient"):
            return True
        return o_host == req_host
    except Exception:
        return False


def _token_matches(candidate: str | None) -> bool:
    expected = _lan_token()
    if not expected or not candidate:
        return False
    return secrets.compare_digest(candidate.strip(), expected)


def _request_has_phone_auth(request: Request) -> bool:
    if _is_vercel():
        return True
    if _is_loopback(request.client.host if request.client else None):
        return True
    if not _lan_enabled():
        return False
    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.lower().startswith("bearer ") and _token_matches(auth_hdr[7:]):
        return True
    if _token_matches(request.cookies.get(AUTH_COOKIE)):
        return True
    if _token_matches(request.query_params.get("token")):
        return True
    return False


def _ws_has_phone_auth(ws: WebSocket) -> bool:
    if not _origin_allowed(ws.headers.get("origin"), ws.headers.get("host")):
        return False
    if _is_vercel():
        return True
    if _is_loopback(ws.client.host if ws.client else None):
        return True
    if not _lan_enabled():
        return False
    if _token_matches(ws.cookies.get(AUTH_COOKIE)):
        return True
    if _token_matches(ws.query_params.get("token")):
        return True
    return False


def _enabled_widgets() -> list[dict[str, Any]]:
    cfg = config_store.get()
    out: list[dict[str, Any]] = []
    for p in cfg.get("pages", []):
        if p.get("enabled", True) is False:
            continue
        for w in p.get("widgets", []):
            out.append(w)
            if w.get("type") == "stack":
                for child in (w.get("options") or {}).get("widgets") or []:
                    if child.get("enabled", True) is not False:
                        out.append(child)
    return out


def _widget_allows_control(*widget_types: str, option_key: str = "control", default: bool = False) -> bool:
    for w in _enabled_widgets():
        if w.get("type") in widget_types:
            opts = w.get("options") or {}
            val = opts.get(option_key)
            if val is True or (val is None and default):
                return True
    return False


def _widget_present(*widget_types: str) -> bool:
    return any(w.get("type") in widget_types for w in _enabled_widgets())


def _get_apps() -> list[dict[str, str]]:
    global _apps_cache, _apps_cache_ts
    if not _apps_cache or time.time() - _apps_cache_ts > 120:
        _apps_cache = discover_windows_apps()
        _apps_cache_ts = time.time()
    return _apps_cache


def _qr_svg(data: str) -> str:
    factory = qrcode.image.svg.SvgPathImage
    img = qrcode.make(data, image_factory=factory, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")


def _record_phone_seen(request: Request, via: str | None = None, extra: dict[str, Any] | None = None) -> None:
    dev_id = request.headers.get("X-PhoneBox-Device") or (request.client.host if request.client else "browser")
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "", dev_id)[:32] or "browser"
    model = request.headers.get("X-PhoneBox-Model") or (
        "USB Phone" if _is_loopback(request.client.host if request.client else None) else "Mobile Browser"
    )
    entry = _phones_seen.get(safe_id, {"id": safe_id, "model": model, "pages": None, "name": None})
    entry["lastSeen"] = int(time.time() * 1000)
    entry["via"] = via or ("USB" if _is_loopback(request.client.host if request.client else None) else "Wi-Fi")
    if extra:
        entry.update(extra)
    _phones_seen[safe_id] = entry


def _build_state(since_ev: int | None = None) -> dict[str, Any]:
    cfg = config_store.get()
    audio = get_master_audio()
    pc = telemetry.pc_snapshot()
    ping = ping_mon.snapshot()
    mute_ids = [s.get("id") for s in cfg.get("shortcuts", []) if s.get("cmd") == "builtin:mute" and s.get("id")]
    toggles = {**_toggles, **{mid: bool(audio.get("muted")) for mid in mute_ids}}

    return {
        "update": None,
        "ts": int(time.time() * 1000),
        "host": platform.node(),
        "os": "windows",
        "cfgVersion": config_store.version,
        "pushVersion": push_store.push_version,
        "evSeq": push_store.seq,
        "rules": [],
        "rulesPaused": None,
        "events": push_store.events_since(since_ev),
        "pc": pc,
        "media": None,
        "audio": audio,
        "ping": ping,
        "privacy": {"mic": False, "camera": False, "micApps": [], "cameraApps": []},
        "obs": {"streaming": False, "recording": False, "recordPaused": False},
        "toggles": toggles,
        "cycles": {},
    }


async def _adb_background_watcher() -> None:
    """Keep adb reverse tcp:PORT tcp:PORT active whenever a USB-debugging phone is plugged in."""
    global _adb_last_devices
    seen_serials: set[str] = set()
    while True:
        try:
            info = await asyncio.to_thread(list_devices, PORT)
            devices = info.get("devices", [])
            _adb_last_devices = devices
            ready = [d for d in devices if d.get("state") == "device"]
            for dev in ready:
                serial = dev["serial"]
                if not dev.get("reverse_active"):
                    await asyncio.to_thread(ensure_reverse_tunnel, serial, PORT)
                if serial not in seen_serials and config_store.get().get("display", {}).get("openOnConnect", True):
                    await asyncio.to_thread(open_on_phone, serial, PORT)
                seen_serials.add(serial)
            active_serials = {d["serial"] for d in ready}
            seen_serials.intersection_update(active_serials)
        except Exception:
            pass
        await asyncio.sleep(4.0)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    watcher = None if _is_vercel() else asyncio.create_task(_adb_background_watcher())
    try:
        yield
    finally:
        if watcher is not None:
            watcher.cancel()


app = FastAPI(title="PhoneBox Web Agent", version=VERSION, lifespan=lifespan)

PAIR_LOGIN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PhoneBox — Pair Device</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#07090d; color:#eef2f6; font:15px/1.5 system-ui,sans-serif; padding:20px; }
  .card { width:100%; max-width:380px; background:#10141b; border:1px solid #232a35;
          border-radius:16px; padding:22px; box-sizing:border-box; }
  h1 { margin:0 0 8px; font-size:19px; }
  p { margin:0 0 16px; color:#8a94a3; font-size:13.5px; }
  input { width:100%; box-sizing:border-box; padding:11px 12px; border-radius:10px;
          border:1px solid #2d3748; background:#07090d; color:#eef2f6; font-size:14px; }
  button { margin-top:12px; width:100%; padding:11px; border:0; border-radius:10px;
           background:#2dd4bf; color:#062b26; font-weight:700; font-size:14px; cursor:pointer; }
</style>
</head>
<body>
  <form class="card" method="get" action="/panel/">
    <h1>Pair this phone</h1>
    <p>Scan the QR code in PhoneBox on your laptop (Settings → Pair over Wi-Fi), or enter the Wi-Fi access token.</p>
    <input name="token" type="password" placeholder="Wi-Fi token" required autocomplete="off">
    <button type="submit">Connect</button>
  </form>
</body>
</html>"""


@app.middleware("http")
async def security_and_rewrite_middleware(request: Request, call_next):
    """Enforce CSRF Origin checks, loopback admin isolation, Wi-Fi token auth, and /agent/api rewrite."""
    path = request.scope.get("path", "")
    if path.startswith("/agent/api/"):
        path = "/api/" + path[len("/agent/api/") :]
        request.scope["path"] = path
    elif path == "/agent/api":
        path = "/api"
        request.scope["path"] = path

    if not _origin_allowed(request.headers.get("origin"), request.headers.get("host")):
        return JSONResponse({"error": "Cross-origin request blocked"}, status_code=403)

    is_vercel = bool(_is_vercel())
    client_host = request.client.host if request.client else None
    # client is None when behind a serverless proxy (Vercel, AWS Lambda, etc.)
    is_local = is_vercel or client_host is None or _is_loopback(client_host)

    # Laptop settings UI and admin endpoints are strictly loopback-only on local runs
    if path == "/" or any(path.startswith(prefix) for prefix in ADMIN_PREFIXES):
        if not is_local:
            return JSONResponse({"error": "Settings and admin endpoints are only reachable on the laptop"}, status_code=403)

    # Wi-Fi clients accessing /panel/ with ?token=... get an HttpOnly session cookie
    elif path.startswith("/panel") and not is_local:
        if not _lan_enabled():
            return JSONResponse({"error": "Wi-Fi access is disabled in laptop settings"}, status_code=403)
        q_tok = request.query_params.get("token")
        if q_tok and _token_matches(q_tok):
            resp = RedirectResponse("/panel/", status_code=302)
            resp.set_cookie(AUTH_COOKIE, _lan_token(), httponly=True, samesite="lax", path="/")
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Referrer-Policy"] = "no-referrer"
            return resp
        if not _request_has_phone_auth(request):
            return HTMLResponse(PAIR_LOGIN_HTML, status_code=401)

    elif path.startswith("/api/") and path not in PUBLIC_NO_AUTH:
        if not _request_has_phone_auth(request):
            return JSONResponse({"error": "Unauthorized: pair via QR code or provide Wi-Fi token"}, status_code=401)

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


# ---------------------------------------------------------------- Static Pages (Settings + Panel)
@app.get("/")
async def serve_settings():
    return FileResponse(AGENT_ASSETS / "settings.html", media_type="text/html; charset=utf-8")


@app.get("/favicon.ico")
async def serve_favicon():
    return FileResponse(AGENT_ASSETS / "phonebox.ico", media_type="image/x-icon")


@app.get("/pair")
@app.get("/pair/")
async def serve_pair(token: str | None = None):
    if token and _token_matches(token):
        resp = RedirectResponse("/panel/", status_code=302)
        resp.set_cookie(AUTH_COOKIE, _lan_token(), httponly=True, samesite="lax", path="/")
        return resp
    return RedirectResponse("/panel/")


@app.get("/panel")
async def redirect_panel(request: Request):
    q = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/panel/{q}")


@app.get("/panel/")
@app.get("/panel/{file_path:path}")
async def serve_panel(file_path: str = "index.html"):
    clean = (file_path or "index.html").lstrip("/")
    if ".." in clean or not re.match(r"^(widgets/)?[A-Za-z0-9_.-]+$", clean):
        raise HTTPException(status_code=404)
    target = (WWW_DIR / clean).resolve()
    if not str(target).startswith(str(WWW_DIR.resolve())) or not target.is_file():
        raise HTTPException(status_code=404)
    ext = target.suffix.lower()
    mime = (
        "text/html; charset=utf-8"
        if ext == ".html"
        else "text/javascript; charset=utf-8"
        if ext == ".js"
        else "text/css; charset=utf-8"
        if ext == ".css"
        else "application/octet-stream"
    )
    return FileResponse(target, media_type=mime)


# ---------------------------------------------------------------- Core State & SSE Stream
@app.get("/api/state")
async def api_state(request: Request, ev: int | None = None):
    if "X-PhoneBox-Panel" in request.headers:
        _record_phone_seen(request)
    return JSONResponse(_build_state(since_ev=ev))


@app.get("/api/stream")
async def api_stream(request: Request):
    _record_phone_seen(request)

    async def event_gen():
        last_seq = push_store.seq
        while not await request.is_disconnected():
            for ev in push_store.events_since(last_seq):
                last_seq = ev["seq"]
                yield f"event: event\ndata: {json.dumps(ev)}\n\n"
            yield f"event: state\ndata: {json.dumps(_build_state(None))}\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------- Catalog & Settings (Loopback Only)
@app.get("/api/catalog")
async def api_catalog():
    return JSONResponse(config_store.catalog())


@app.get("/api/config")
async def api_config(request: Request):
    if "X-PhoneBox-Panel" in request.headers:
        _record_phone_seen(request)
    return JSONResponse({"version": config_store.version, "config": config_store.to_public()})


@app.get("/api/settings")
async def api_get_settings(response: Response):
    response.headers["X-Config-Version"] = str(config_store.version)
    return JSONResponse(config_store.get(), headers={"X-Config-Version": str(config_store.version)})


@app.put("/api/settings")
async def api_put_settings(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Settings must be a JSON object"}, status_code=400)

    ver_hdr = request.headers.get("X-Config-Version")
    expected = int(ver_hdr) if ver_hdr and ver_hdr.isdigit() else None
    ok, err = config_store.save(body, expected_version=expected)
    if not ok:
        return JSONResponse({"error": err}, status_code=409)
    ping_mon.host = str(body.get("ping", {}).get("host", "1.1.1.1"))
    return JSONResponse({"version": config_store.version})


# ---------------------------------------------------------------- Connection, USB ADB & Wi-Fi QR
@app.get("/api/info")
async def api_info():
    adb_path = find_adb_executable()
    devices = _adb_last_devices or list_devices(PORT).get("devices", [])
    ready_serials = [d["serial"] for d in devices if d.get("state") == "device"]
    usb_connected = len(ready_serials) > 0
    recent_phone = any((time.time() * 1000 - p.get("lastSeen", 0)) < 20_000 for p in _phones_seen.values())
    via = "USB" if usb_connected else ("Wi-Fi" if recent_phone else None)

    unauth = [d for d in devices if d.get("state") == "unauthorized"]
    usb_problem = "Phone connected over USB — tap 'Allow USB debugging' on your phone." if unauth else None

    return JSONResponse(
        {
            "version": VERSION,
            "os": "windows",
            "sensors": {"lhm": telemetry.lhm_status},
            "configPath": str(CONFIG_PATH),
            "logPath": str(BASE_DIR / "data"),
            "adb": adb_path,
            "connected": usb_connected or recent_phone,
            "via": via,
            "devices": ready_serials,
            "appMissing": [],
            "usbProblem": usb_problem,
            "webviewProblem": None,
        }
    )


@app.get("/api/lan")
async def api_lan():
    ip = get_lan_ip()
    hosts = [ip] if ip and ip != "127.0.0.1" else []
    return JSONResponse(
        {
            "configured": _lan_enabled(),
            "active": _lan_enabled(),
            "port": PORT,
            "restartNeeded": False,
            "portProblem": None,
            "hosts": hosts,
            "fingerprint": "token-cookie",
        }
    )


@app.post("/api/pair/start")
async def api_pair_start():
    if not _lan_enabled():
        return JSONResponse({"enabled": False, "configured": False})
    ip = get_lan_ip()
    hosts = [ip] if ip and ip != "127.0.0.1" else ["127.0.0.1"]
    _pair_state["attempt"] += 1
    _pair_state["code"] = secrets.token_urlsafe(12)
    _pair_state["expiresAt"] = int((time.time() + 300) * 1000)

    token = _lan_token()
    panel_url = f"http://{hosts[0]}:{PORT}/panel/?token={token}"
    usb_url = f"http://localhost:{PORT}/panel/"
    return JSONResponse(
        {
            "enabled": True,
            "pc": platform.node(),
            "hosts": hosts,
            "port": PORT,
            "expiresAt": _pair_state["expiresAt"],
            "claims": _pair_state["claims"],
            "attempt": _pair_state["attempt"],
            "check": f"TOKEN-{token[:6].upper()}",
            "link": panel_url,
            "qr": _qr_svg(panel_url),
            "app": usb_url,
            "appQr": _qr_svg(usb_url),
        }
    )


@app.get("/api/pair/status")
async def api_pair_status():
    return JSONResponse({"claims": _pair_state["claims"]})


@app.post("/api/pair/cancel")
async def api_pair_cancel():
    return JSONResponse({"ok": True})


@app.post("/api/phone/open")
async def api_phone_open():
    res = await asyncio.to_thread(open_on_phone, None, PORT)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.get("/api/adb/devices")
async def api_adb_devices():
    return JSONResponse(await asyncio.to_thread(list_devices, PORT))


@app.post("/api/adb/reverse")
async def api_adb_reverse(serial: str | None = None):
    res = await asyncio.to_thread(ensure_reverse_tunnel, serial, PORT)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/adb/wireless")
async def api_adb_wireless(serial: str | None = None):
    res = await asyncio.to_thread(enable_wireless_adb, serial, 5555)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


# ---------------------------------------------------------------- Live Laptop Screen & Trackpad / Input
@app.get("/api/screen/frame")
async def api_screen_frame(q: int = 62, w: int = 1280):
    if not _widget_present("screen"):
        return JSONResponse({"error": "Laptop screen widget is not enabled on any page"}, status_code=403)
    jpeg, _, _ = await asyncio.to_thread(capture_screen_jpeg, max(20, min(95, q)), max(320, min(1920, w)))
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.websocket("/api/trackpad")
async def ws_trackpad(websocket: WebSocket):
    if not _ws_has_phone_auth(websocket):
        await websocket.close(code=1008)
        return
    if not (
        _widget_allows_control("trackpad", option_key="control", default=False)
        or _widget_allows_control("screen", option_key="control", default=True)
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 4096:
                continue
            try:
                msg = json.loads(raw)
                if isinstance(msg, dict):
                    await asyncio.to_thread(execute_trackpad, msg)
            except Exception:
                pass
    except WebSocketDisconnect:
        pass


@app.post("/api/trackpad")
async def post_trackpad(request: Request):
    if not (
        _widget_allows_control("trackpad", option_key="control", default=False)
        or _widget_allows_control("screen", option_key="control", default=True)
    ):
        return JSONResponse({"ok": False, "error": "Trackpad/screen control is disabled in settings"}, status_code=403)
    try:
        msg = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)
    if isinstance(msg, dict):
        await asyncio.to_thread(execute_trackpad, msg)
    return JSONResponse({"ok": True})


@app.post("/api/dictate")
async def api_dictate(text: str = ""):
    if not (
        _widget_allows_control("dictate", option_key="control", default=False)
        or _widget_allows_control("screen", option_key="control", default=True)
    ):
        return JSONResponse({"error": "Typing from phone is disabled in widget settings"}, status_code=403)
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).strip()
    if not cleaned:
        return JSONResponse({"error": "nothing to type"}, status_code=400)
    await asyncio.to_thread(type_text, cleaned)
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- Audio, Media, Control Deck & Shortcuts
@app.post("/api/volume")
async def api_volume(level: int | None = None, op: str | None = None):
    snap = await asyncio.to_thread(set_master_volume, level, op)
    return JSONResponse(snap)


@app.get("/api/media")
async def api_media():
    return JSONResponse({"media": None})


@app.post("/api/media/{action}")
async def api_media_action(action: str):
    ok = await asyncio.to_thread(media_transport, action)
    return JSONResponse({"ok": ok}, status_code=200 if ok else 400)


@app.get("/api/controls/state")
async def api_controls_state():
    cfg = config_store.get()
    controls = cfg.get("controls", {})
    audio_deck = await asyncio.to_thread(get_audio_deck_snapshot)
    bright = await asyncio.to_thread(get_display_brightness)
    monitors = [
        {
            "id": "display",
            "name": "Laptop Display",
            "brightness": bright if bright is not None else 75,
            "width": 1920,
            "height": 1080,
            "hz": 60,
        }
    ]
    return JSONResponse(
        {
            "platform": "windows",
            "hardwareLoading": False,
            "mediaError": None,
            "ducking": False,
            "sleep": [],
            "audio": audio_deck,
            "media": [],
            "monitors": monitors,
            "powerPlans": [],
            "midi": [],
            "allowListening": bool(controls.get("allowListening")),
            "allowPower": bool(controls.get("allowPower")),
            "actions": [],
            "shortcuts": [
                {"id": s.get("id"), "name": s.get("label"), "kind": "shortcut", "state": None, "available": True}
                for s in cfg.get("shortcuts", [])
            ],
            "profiles": controls.get("profiles", []),
            "micsToUnmute": 0,
        }
    )


@app.post("/api/controls/command/{kind}")
async def api_controls_command(
    kind: str,
    id: str | None = None,
    op: str | None = None,
    value: int | None = None,
    muted: bool | None = None,
):
    if kind in ("device", "session", "default", "panic"):
        res = await asyncio.to_thread(control_audio_target, kind, id, op, value, muted)
        return JSONResponse(res)
    if kind == "brightness" and value is not None:
        ok = await asyncio.to_thread(set_display_brightness, value)
        return JSONResponse({"ok": ok})
    if kind == "desktop":
        await asyncio.to_thread(show_desktop)
        return JSONResponse({"ok": True})
    if kind == "lock":
        await asyncio.to_thread(lock_workstation)
        return JSONResponse({"ok": True})
    if kind == "monitor-off":
        await asyncio.to_thread(monitor_off)
        return JSONResponse({"ok": True})
    if kind == "media" and op:
        ok = await asyncio.to_thread(media_transport, op)
        return JSONResponse({"ok": ok})
    return JSONResponse({"ok": True})


@app.post("/api/run/{shortcut_id}")
async def api_run_shortcut(shortcut_id: str, hold: bool = False):
    cfg = config_store.get()
    shortcuts = cfg.get("shortcuts", [])
    sc = next((s for s in shortcuts if s.get("id") == shortcut_id), None)
    if sc and hold:
        lp = sc.get("longPress")
        sc = next((s for s in shortcuts if s.get("id") == lp), None) if lp and lp != shortcut_id else None
    if not sc:
        return JSONResponse({"error": "unknown shortcut"}, status_code=404)
    if sc.get("toggle"):
        _toggles[shortcut_id] = not _toggles.get(shortcut_id, False)
    ok, err = await asyncio.to_thread(run_shortcut_entry, sc)
    if not ok:
        return JSONResponse({"ok": False, "error": "The shortcut failed on the laptop."}, status_code=500)
    return JSONResponse({"ok": True})


@app.post("/api/shortcuts/test")
async def api_shortcuts_test(request: Request):
    sc = await request.json()
    ok, err = await asyncio.to_thread(run_shortcut_entry, sc)
    return JSONResponse({"ok": ok, "error": err}, status_code=200 if ok else 400)


# ---------------------------------------------------------------- Processes & Apps
@app.get("/api/procs")
async def api_procs(top: int = 120):
    return JSONResponse(await asyncio.to_thread(list_processes, top))


@app.get("/api/procs/detail")
async def api_procs_detail(name: str):
    return JSONResponse(await asyncio.to_thread(process_detail, name))


@app.post("/api/procs/kill")
async def api_procs_kill(name: str | None = None, pid: int | None = None):
    if _is_vercel():
        return JSONResponse({"killed": 0, "failed": 0, "error": "Disabled in cloud preview"}, status_code=403)
    if not _widget_allows_control("processes", option_key="allowKill", default=True):
        return JSONResponse({"killed": 0, "failed": 0, "error": "Terminating processes is disabled in settings"}, status_code=403)
    code, res = await asyncio.to_thread(kill_process, name, pid)
    return JSONResponse(res, status_code=code)


@app.get("/api/apps")
async def api_apps():
    apps = await asyncio.to_thread(_get_apps)
    return JSONResponse({"supported": True, "canOpen": _widget_present("apps", "app-dock"), "apps": apps})


@app.get("/api/apps/icon")
async def api_apps_icon(id: str):
    apps = _get_apps()
    app_entry = next((a for a in apps if a["id"] == id), None)
    letter = app_entry["name"][0].upper() if app_entry and app_entry["name"] else "A"
    hue = abs(hash(id)) % 360
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">'
        f'<rect x="6" y="6" width="84" height="84" rx="20" fill="hsl({hue} 65% 48%)"/>'
        f'<text x="48" y="62" font-family="system-ui,sans-serif" font-size="42" font-weight="700" text-anchor="middle" fill="#fff">{letter}</text>'
        f"</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.post("/api/apps/open")
async def api_apps_open(id: str):
    if not _widget_present("apps", "app-dock"):
        return JSONResponse({"error": "Add an Apps widget to an enabled page to open apps"}, status_code=403)
    apps = await asyncio.to_thread(_get_apps)
    app_entry = next((a for a in apps if a["id"] == id), None)
    if not app_entry:
        return JSONResponse({"error": "Unknown app"}, status_code=404)
    try:
        os.startfile(app_entry["target"])  # type: ignore[attr-defined]
        return JSONResponse({"ok": True})
    except Exception:
        return JSONResponse({"error": "Failed to launch app"}, status_code=500)


# ---------------------------------------------------------------- Phones, Network, Webhooks & Optional Stubs
@app.get("/api/phones")
async def api_phones():
    return JSONResponse(list(_phones_seen.values()))


@app.post("/api/phone/battery")
async def api_phone_battery(
    request: Request,
    level: int = 0,
    plugged: bool = False,
    temp: float | None = None,
    source: str | None = None,
    viewWidth: int | None = None,
    viewHeight: int | None = None,
):
    _record_phone_seen(
        request,
        via="USB" if source == "usb" else "Wi-Fi",
        extra={"viewport": f"{viewWidth}x{viewHeight}" if viewWidth and viewHeight else None},
    )
    return JSONResponse({"ok": True})


@app.get("/api/network/adapters")
async def api_network_adapters():
    return JSONResponse(list_network_adapters())


@app.get("/api/batteries")
async def api_batteries():
    import psutil

    batt = psutil.sensors_battery()
    devs = []
    if batt:
        devs.append(
            {
                "name": platform.node(),
                "level": round(batt.percent),
                "kind": "laptop",
                "charging": bool(batt.power_plugged),
            }
        )
    return JSONResponse({"devices": devs})


@app.get("/api/latency")
async def api_latency():
    return JSONResponse({})


@app.get("/api/push")
async def api_get_push():
    return JSONResponse(push_store.live_push())


@app.post("/api/push/{key}")
async def api_set_push(key: str, request: Request, value: str | None = None, ttl: float | None = None):
    body_bytes = await request.body()
    val: Any = True
    if body_bytes:
        raw = body_bytes.decode("utf-8", errors="replace")
        try:
            val = json.loads(raw)
        except Exception:
            val = raw
    elif value is not None:
        val = value
    ver = push_store.set_push(key, val, ttl)
    return JSONResponse({"ok": True, "key": key, "version": ver})


@app.delete("/api/push")
async def api_clear_push():
    push_store.delete_push(None)
    return JSONResponse({"ok": True})


@app.delete("/api/push/{key}")
async def api_del_push(key: str):
    if not push_store.delete_push(key):
        return JSONResponse({}, status_code=404)
    return JSONResponse({"ok": True})


@app.post("/api/notify")
async def api_notify(request: Request):
    data = await request.json()
    ev = push_store.emit("notify", data)
    return JSONResponse(ev)


@app.post("/api/goto/{page}")
async def api_goto(page: str, countdown: int | None = None):
    ev = push_store.emit("goto", {"page": page, "countdown": countdown})
    return JSONResponse(ev)


@app.post("/api/refresh")
async def api_refresh():
    return JSONResponse(push_store.emit("refresh"))


@app.post("/api/rules/test")
async def api_rules_test(request: Request):
    r = await request.json()
    if r.get("then") == "goto" and r.get("page"):
        push_store.emit("goto", {"page": r["page"], "name": r.get("name"), "countdown": r.get("countdownSec")})
    elif r.get("then") == "notify":
        push_store.emit("notify", {"title": r.get("name") or "PhoneBox", "text": r.get("text") or "test", "level": r.get("level") or "info"})
    return JSONResponse({"ok": True})


@app.post("/api/rules/pause")
async def api_rules_pause():
    return JSONResponse({"pausedUntil": None})


@app.get("/api/update")
async def api_update():
    return JSONResponse(
        {
            "status": {"agentVersion": VERSION, "appVersion": VERSION, "latest": VERSION, "agentUpdate": False, "appUpdate": False, "state": "idle"},
            "auto": False,
            "installed": True,
        }
    )


@app.get("/api/quotas")
async def api_quotas():
    return JSONResponse({"providers": []})


@app.get("/api/work")
async def api_work():
    return JSONResponse({"sessions": [], "github": None})


@app.get("/api/calendar")
async def api_calendar():
    return JSONResponse({"updated": int(time.time() * 1000), "errors": [], "events": []})


@app.get("/api/obs")
async def api_obs():
    return JSONResponse({"enabled": False, "control": False, "snapshot": None})


@app.get("/api/discord")
async def api_discord():
    return JSONResponse({"enabled": False, "snapshot": None})


@app.get("/api/steam")
async def api_steam():
    return JSONResponse({"enabled": False, "snapshot": None})


@app.get("/api/steam/games")
async def api_steam_games():
    return JSONResponse([])


@app.get("/api/steam/library")
async def api_steam_library():
    return JSONResponse({"enabled": False, "found": False, "games": []})


@app.get("/api/ha/entities")
async def api_ha_entities():
    return JSONResponse({"configured": False, "error": None, "entities": []})


@app.get("/api/ha/states")
async def api_ha_states():
    return JSONResponse({"configured": False, "error": None, "entities": []})


@app.get("/api/docker")
async def api_docker():
    return JSONResponse({"snapshot": {"available": False, "containers": []}, "control": False})


@app.get("/api/feeds")
async def api_feeds():
    return JSONResponse({"items": [], "errors": []})


@app.get("/api/photos")
async def api_photos():
    return JSONResponse({"ids": [], "error": None, "scanning": False})


@app.get("/api/spectrum")
async def api_spectrum():
    return JSONResponse({"shown": False, "active": False, "b": None})


@app.get("/api/approvals")
async def api_approvals():
    return JSONResponse({"items": []})


@app.get("/api/charge")
async def api_charge():
    return JSONResponse({"phone": None, "power": None, "error": None})


@app.get("/api/stocks")
async def api_stocks():
    return JSONResponse({"quotes": []})


@app.get("/api/claude/hook")
@app.get("/api/codex/hook")
@app.get("/api/cursor/hook")
@app.get("/api/workbuddy/hook")
async def api_hooks():
    return JSONResponse({"installed": False, "path": "", "paths": []})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host=HOST, port=PORT, log_level="info")
