"""Windows Core Audio controller for master volume, per-app sessions, devices, and media keys."""

from __future__ import annotations

import ctypes
import sys
import threading
from contextlib import contextmanager
from typing import Any

if sys.platform == "win32":
    import comtypes
    from pycaw.constants import AudioDeviceState
    from pycaw.pycaw import AudioUtilities
else:
    comtypes = None
    AudioDeviceState = None
    AudioUtilities = None

# Win32 virtual key codes for media transport
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002

_com_tls = threading.local()


@contextmanager
def _com_context():
    if comtypes is None:
        raise RuntimeError("Windows Core Audio is unavailable on this platform")
    if not getattr(_com_tls, "initialized", False):
        comtypes.CoInitialize()
        _com_tls.initialized = True
    yield


def _send_vk(vk: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _set_default_audio_endpoint(device_id: str, role: int = 0) -> bool:
    """Switch default Windows audio endpoint via IPolicyConfig COM interface."""
    try:
        from comtypes import CLSCTX_ALL, GUID, COMMETHOD, HRESULT, IUnknown
        from ctypes import c_int, c_wchar_p

        class IPolicyConfig(IUnknown):
            _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetMixFormat", (["in"], c_wchar_p, "pwstrDeviceId"), (["out"], ctypes.c_void_p, "ppFormat")),
                COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], c_int, "bDefault"), (["out"], ctypes.c_void_p, "ppFormat")),
                COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], c_wchar_p, "pwstrDeviceId")),
                COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "pEndpointFormat"), (["in"], ctypes.c_void_p, "MixFormat")),
                COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], c_int, "bDefault"), (["out"], ctypes.c_void_p, "pmftDefaultPeriod"), (["out"], ctypes.c_void_p, "pmftMinimumPeriod")),
                COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "pmftPeriod")),
                COMMETHOD([], HRESULT, "GetShareMode", (["in"], c_wchar_p, "pwstrDeviceId"), (["out"], ctypes.c_void_p, "pMode")),
                COMMETHOD([], HRESULT, "SetShareMode", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "mode")),
                COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "key"), (["out"], ctypes.c_void_p, "pv")),
                COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], ctypes.c_void_p, "key"), (["in"], ctypes.c_void_p, "pv")),
                COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], c_int, "role")),
                COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], c_wchar_p, "pwstrDeviceId"), (["in"], c_int, "bVisible")),
            ]

        CLSID_PolicyConfigClient = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")
        policy = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, IPolicyConfig, CLSCTX_ALL)
        policy.SetDefaultEndpoint(device_id, role)
        return True
    except Exception:
        return False


def get_master_audio() -> dict[str, Any]:
    """Return PhoneBox AudioSnapshot: {volume, muted, canControl}."""
    try:
        with _com_context():
            spk = AudioUtilities.GetSpeakers()
            ep = spk.EndpointVolume
            vol = round(float(ep.GetMasterVolumeLevelScalar()) * 100)
            muted = bool(ep.GetMute())
            return {"volume": max(0, min(100, vol)), "muted": muted, "canControl": True}
    except Exception:
        return {"volume": 0, "muted": False, "canControl": False}


def set_master_volume(level: int | None = None, op: str | None = None) -> dict[str, Any]:
    """Adjust master volume or mute state and return updated AudioSnapshot."""
    try:
        with _com_context():
            spk = AudioUtilities.GetSpeakers()
            ep = spk.EndpointVolume
            cur = round(float(ep.GetMasterVolumeLevelScalar()) * 100)
            muted = bool(ep.GetMute())

            if op == "mute":
                ep.SetMute(0 if muted else 1, None)
            elif op in ("up", "down"):
                nxt = max(0, min(100, cur + (5 if op == "up" else -5)))
                ep.SetMasterVolumeLevelScalar(nxt / 100.0, None)
                if nxt > 0 and muted:
                    ep.SetMute(0, None)
            elif level is not None:
                nxt = max(0, min(100, int(level)))
                ep.SetMasterVolumeLevelScalar(nxt / 100.0, None)
                if nxt > 0 and muted:
                    ep.SetMute(0, None)
    except Exception:
        pass
    return get_master_audio()


def get_audio_deck_snapshot() -> dict[str, Any]:
    """Return PhoneBox ControlDeck Audio object with active devices and per-app sessions."""
    try:
        with _com_context():
            try:
                default_out = AudioUtilities.GetSpeakers().id
            except Exception:
                default_out = None
            try:
                default_in = AudioUtilities.GetMicrophone().id
            except Exception:
                default_in = None

            devices: list[dict[str, Any]] = []
            for dev in AudioUtilities.GetAllDevices():
                if getattr(dev, "state", None) != AudioDeviceState.Active:
                    continue
                dev_id = getattr(dev, "id", "") or ""
                is_input = dev_id.startswith("{0.0.1.")
                direction = "input" if is_input else "output"
                is_def = dev_id == (default_in if is_input else default_out)
                vol = 100
                muted = False
                can_ctrl = False
                try:
                    ep = dev.EndpointVolume
                    vol = round(float(ep.GetMasterVolumeLevelScalar()) * 100)
                    muted = bool(ep.GetMute())
                    can_ctrl = True
                except Exception:
                    pass
                devices.append(
                    {
                        "id": dev_id,
                        "name": getattr(dev, "FriendlyName", None) or "Audio Device",
                        "direction": direction,
                        "default": is_def,
                        "volume": max(0, min(100, vol)),
                        "muted": muted,
                        "peak": 0.0,
                        "channels": 2,
                        "canControl": can_ctrl,
                        "channelVolumes": None,
                    }
                )

            sessions: list[dict[str, Any]] = []
            seen_names: set[str] = set()
            for sess in AudioUtilities.GetAllSessions():
                proc = sess.Process
                if not proc:
                    continue
                name = proc.name()
                clean_name = name[:-4] if name.lower().endswith(".exe") else name
                sid = f"{clean_name}:{proc.pid}"
                if sid in seen_names:
                    continue
                seen_names.add(sid)
                try:
                    sv = sess.SimpleAudioVolume
                    vol = round(float(sv.GetMasterVolume()) * 100)
                    muted = bool(sv.GetMute())
                except Exception:
                    continue
                sessions.append(
                    {
                        "id": sid,
                        "name": clean_name.capitalize(),
                        "pid": proc.pid,
                        "deviceId": default_out or "default",
                        "volume": max(0, min(100, vol)),
                        "muted": muted,
                        "peak": 0.0,
                    }
                )

            defaults: dict[str, str] = {}
            if default_out:
                defaults["output:0"] = default_out
                defaults["output:1"] = default_out
                defaults["output:2"] = default_out
            if default_in:
                defaults["input:0"] = default_in
                defaults["input:1"] = default_in
                defaults["input:2"] = default_in

            return {
                "available": True,
                "error": None,
                "defaults": defaults,
                "devices": devices,
                "sessions": sessions,
            }
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
            "defaults": {},
            "devices": [],
            "sessions": [],
        }


def control_audio_target(
    kind: str,
    target_id: str | None,
    op: str | None = None,
    value: int | None = None,
    muted: bool | None = None,
) -> dict[str, Any]:
    """Apply volume/mute/default-device commands from PhoneBox Control Deck."""
    with _com_context():
        if kind == "device" and target_id:
            for dev in AudioUtilities.GetAllDevices():
                if getattr(dev, "id", None) == target_id:
                    ep = dev.EndpointVolume
                    if value is not None:
                        v = max(0, min(100, int(value)))
                        ep.SetMasterVolumeLevelScalar(v / 100.0, None)
                    if muted is not None:
                        ep.SetMute(1 if muted else 0, None)
                    return {"ok": True}
            return {"ok": False, "error": "Device unavailable"}

        if kind == "session" and target_id:
            for sess in AudioUtilities.GetAllSessions():
                proc = sess.Process
                if not proc:
                    continue
                name = proc.name()
                clean_name = name[:-4] if name.lower().endswith(".exe") else name
                sid = f"{clean_name}:{proc.pid}"
                if sid == target_id or str(proc.pid) == target_id or clean_name.lower() == target_id.lower():
                    sv = sess.SimpleAudioVolume
                    if value is not None:
                        v = max(0, min(100, int(value)))
                        sv.SetMasterVolume(v / 100.0, None)
                    if muted is not None:
                        sv.SetMute(1 if muted else 0, None)
                    return {"ok": True}
            return {"ok": False, "error": "Session unavailable"}

        if kind == "default" and target_id:
            roles = [1] if op == "media" else [2] if op == "communications" else [0] if op == "console" else [0, 1, 2]
            ok = all(_set_default_audio_endpoint(target_id, r) for r in roles)
            return {"ok": ok, "error": None if ok else "Failed to switch audio device"}

        if kind == "panic":
            for dev in AudioUtilities.GetAllDevices():
                if getattr(dev, "state", None) == AudioDeviceState.Active:
                    try:
                        dev.EndpointVolume.SetMute(1, None)
                    except Exception:
                        pass
            return {"ok": True}

    return {"ok": False, "error": "Unknown audio command"}


def media_transport(action: str) -> bool:
    """Trigger system media transport keys."""
    mapping = {
        "playpause": VK_MEDIA_PLAY_PAUSE,
        "play": VK_MEDIA_PLAY_PAUSE,
        "pause": VK_MEDIA_PLAY_PAUSE,
        "next": VK_MEDIA_NEXT_TRACK,
        "prev": VK_MEDIA_PREV_TRACK,
        "stop": VK_MEDIA_STOP,
    }
    vk = mapping.get(action.lower())
    if vk is None:
        return False
    _send_vk(vk)
    return True
