# PhoneBox Web Agent

A complete, browser-ready implementation matching **PhoneBox** (`ersinkoc/phonebox`), turning an Android phone into a live USB/Wi-Fi remote control deck, screen mirror, and system monitor for your Windows laptop — without needing .NET 10 SDK or sideloading an APK.

## Features

- **Exact PhoneBox UI & Visual Editor**
  - **Laptop Editor (`http://127.0.0.1:<port>/`)**: Drag-and-drop 12×6 grid editor, 138 widgets, 31 templates, live preview, shortcuts, and appearance settings.
  - **Mobile Web Panel (`http://<host>:<port>/panel/`)**: Full swipeable dashboard in your phone's browser.
- **USB (One-Time USB Debugging) & Wi-Fi QR Pairing**
  - **USB Mode**: Automatically detects USB-debugging Android phones via `adb.exe`, runs `adb reverse tcp:<port> tcp:<port>`, and opens `http://localhost:<port>/panel/` on your phone.
  - **Wi-Fi Mode**: Scan the QR code in **Settings → Wi-Fi → Pair a phone over Wi-Fi** to authenticate and open `http://<laptop-ip>:<port>/panel/` over LAN.
- **Live Laptop Screen Mirror & Full Control (`screen` widget)**
  - Live laptop screen mirror in mobile browser with tap-to-click, long-press right-click, scrolling, remote keyboard typing, `Win` / `Alt+Tab` / `Esc` / `Enter` keys, and PhoneBox's multi-touch Trackpad.
- **Audio & Media Control**
  - Master volume & mute, per-application audio mixer (Chrome, Spotify, Discord, etc.), default playback device switching, and media keys.
- **System Telemetry**
  - Live **CPU % & CPU Temp**, **GPU % & GPU Temp**, **RAM usage**, disk usage, network upload/download speed, ping, and running process monitor/killer.
- **Clock, Weather & Focus**
  - Digital/analog/world clocks, Open-Meteo live weather & forecast, and Pomodoro focus timer + daily checklist/notes.

## Security Model

- **Loopback-Only Admin Isolation**: Settings (`/`), configuration edits (`/api/settings`), QR pairing (`/api/pair/*`), and ADB controls (`/api/adb/*`) are strictly restricted to `127.0.0.1` / `localhost`.
- **Wi-Fi Token Authentication**: LAN clients must pair via the QR link (`?token=<lan-token>`), which sets an `HttpOnly; SameSite=Lax` session cookie (`pb_auth`). Unauthenticated Wi-Fi requests to `/panel/`, `/api/*`, or `/api/trackpad` WebSocket are rejected (`401`/`1008`).
- **CSRF & Clickjacking Protection**: Cross-origin `Origin` headers are blocked (`403`), and `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `X-Frame-Options: SAMEORIGIN` headers are enforced.
- **Widget-Level Control Gates**: Trackpad, screen capture, typing, app launching, and process termination require the corresponding widget/control option to be enabled on an active page.
- **No Secrets in Git**: Runtime `data/config.json` (which stores generated LAN/webhook tokens) and `.venv/` are excluded via `.gitignore`.

## Quick Start

```powershell
.\start-phonebox.ps1
```

### Real CPU & GPU Temperatures on Windows

Windows blocks unprivileged thermal sensor reads by default. Run `.\setup-sensors.ps1` (or launch **LibreHardwareMonitor** as Administrator with **Options → Remote Web Server → Run** on port `8085`) to display live AMD/Intel CPU & GPU die temperatures.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
