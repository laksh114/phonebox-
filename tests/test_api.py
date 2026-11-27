"""Automated integration and security tests for PhoneBox Web Agent."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from main import app as _app, config_store  # renamed to avoid Vercel AST false-positive

local_client = TestClient(_app)
lan_client = TestClient(_app, client=("192.168.1.55", 51234))


def test_static_pages_served_and_security_headers() -> None:
    r_root = local_client.get("/")
    assert r_root.status_code == 200
    assert "PhoneBox" in r_root.text
    assert r_root.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_root.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert r_root.headers.get("Referrer-Policy") == "no-referrer"

    r_panel = local_client.get("/panel/")
    assert r_panel.status_code == 200
    assert "main.js" in r_panel.text

    r_screen_js = local_client.get("/panel/widgets/screen.js")
    assert r_screen_js.status_code == 200
    assert "W.screen" in r_screen_js.text


def test_lan_security_isolation_and_qr_pairing() -> None:
    # Unauthenticated LAN client is blocked from admin & phone endpoints
    assert lan_client.get("/").status_code == 403
    assert lan_client.get("/api/settings").status_code == 403
    assert lan_client.post("/api/pair/start").status_code == 403
    assert lan_client.get("/api/adb/devices").status_code == 403
    assert lan_client.get("/panel/").status_code == 401
    assert lan_client.get("/agent/api/state").status_code == 401
    assert lan_client.get("/agent/api/screen/frame").status_code == 401
    assert lan_client.post("/api/trackpad", json={"type": "click"}).status_code == 401

    # Pairing QR generated on localhost gives valid token for Wi-Fi browser
    pair = local_client.post("/api/pair/start")
    assert pair.status_code == 200
    link = pair.json()["link"]
    token = link.split("token=")[1]
    assert token == config_store.get()["lan"]["token"]

    # LAN client opening /panel/?token=... gets HttpOnly cookie and access
    paired = TestClient(_app, client=("192.168.1.55", 51235))
    r_login = paired.get(f"/panel/?token={token}", follow_redirects=False)
    assert r_login.status_code == 302
    assert "pb_auth=" in r_login.headers.get("set-cookie", "")

    # Paired LAN client can now read phone panel & state, but still cannot touch laptop admin endpoints
    assert paired.get("/panel/").status_code == 200
    assert paired.get("/agent/api/state").status_code == 200
    assert paired.get("/api/settings").status_code == 403


def test_cross_origin_csrf_blocked() -> None:
    res = local_client.post(
        "/api/volume?op=mute",
        headers={"Origin": "https://evil.example.com", "Host": "127.0.0.1:8765"},
    )
    assert res.status_code == 403


def test_catalog_and_config_endpoints() -> None:
    cat = local_client.get("/api/catalog")
    assert cat.status_code == 200
    data = cat.json()
    assert data["cols"] == 12
    assert data["rows"] == 6
    assert any(w["type"] == "screen" for w in data["widgets"])
    assert any(t["id"] == "screen" for t in data["templates"])

    cfg = local_client.get("/agent/api/config")
    assert cfg.status_code == 200
    cfg_data = cfg.json()
    assert "version" in cfg_data
    page_ids = [p["id"] for p in cfg_data["config"]["pages"]]
    assert "home" in page_ids
    assert "screen" in page_ids
    assert "focus" in page_ids


def test_state_and_telemetry_schema() -> None:
    res = local_client.get("/agent/api/state")
    assert res.status_code == 200
    state = res.json()
    pc = state["pc"]
    assert isinstance(pc["cpu"], (int, float))
    assert pc["ramTotalGb"] > 0
    assert pc["ramUsedGb"] >= 0
    assert "gpu" in pc and "name" in pc["gpu"]
    assert "audio" in state and "volume" in state["audio"]


def test_controls_procs_apps_and_screen() -> None:
    ctrl = local_client.get("/agent/api/controls/state")
    assert ctrl.status_code == 200
    cdata = ctrl.json()
    assert "audio" in cdata
    assert "devices" in cdata["audio"]

    procs = local_client.get("/agent/api/procs?top=10")
    assert procs.status_code == 200
    assert procs.json()["total"] > 0

    apps = local_client.get("/api/apps")
    assert apps.status_code == 200
    assert len(apps.json()["apps"]) > 0

    frame = local_client.get("/agent/api/screen/frame?q=50&w=640")
    assert frame.status_code == 200
    assert frame.headers["content-type"].startswith("image/jpeg")
    assert len(frame.content) > 1000


def test_trackpad_websocket_and_nan_safety() -> None:
    with local_client.websocket_connect("/api/trackpad") as ws:
        ws.send_text(json.dumps({"type": "move", "dx": 0, "dy": 0}))
        ws.send_text(json.dumps({"type": "screen_move", "nx": "NaN", "ny": "Infinity"}))


def test_settings_put_version_conflict() -> None:
    res = local_client.get("/api/settings")
    assert res.status_code == 200
    ver = res.headers["X-Config-Version"]
    body = res.json()

    conflict = local_client.put(
        "/api/settings",
        headers={"X-Config-Version": "999999"},
        json=body,
    )
    assert conflict.status_code == 409

    ok = local_client.put(
        "/api/settings",
        headers={"X-Config-Version": ver},
        json=body,
    )
    assert ok.status_code == 200
