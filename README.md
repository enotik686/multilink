# Multilink

**English** · [Русский](README.ru.md)

A Windows app that combines several internet connections (Ethernet, Wi-Fi, a phone over USB or hotspot) so downloads go faster.

## Features

- Bonds connections through a local SOCKS5/HTTP proxy, balancing by each connection's speed. The system proxy is set via a PAC file with a `DIRECT` fallback, so the internet keeps working if the app closes.
- Speeds up Steam, Epic Games, torrents, Xbox / Microsoft Store / Windows Update, launchers (Battle.net, EA, Ubisoft, GOG, Riot, etc.) and cloud storage automatically. Any other program can be added by hand.
- Messengers and calls (WhatsApp, Telegram, Discord, Zoom, etc.) go directly through the main connection, so long-lived connections don't drop if a phone hotspot disconnects.
- A window with the speed of every connection, a 1–60 minute graph, a speed test, and a tray icon.
- Download and upload limits per connection.
- "Backup" mode: a connection is used only when the main one is busy or down.
- Game mode: games go through the connection with the lowest ping to the chosen region.
- 14 interface languages (English by default), switchable on the fly.
- Every change to Windows (proxy, routes, QoS, interface metrics) is temporary and is rolled back after a crash. If the PC was shut down or the app crashed, proxy settings are restored at the next Windows sign-in even if Multilink isn't running.

## Install

Download `Multilink-Setup.exe` from Releases and run it. See [Instructions.txt](Instructions.txt) for details.

## Build from source

```powershell
python -m venv venv
venv\Scripts\pip install pyinstaller pystray pillow customtkinter
.\build.ps1 -Python venv\Scripts\python.exe
```

The installer appears in `dist\Multilink-Setup.exe`. To run without building: `python multilink_app.py` as administrator.

## Translations

UI strings live in `locales/*.json` (key: the Russian source string). `locales/extract.py` collects the keys from the code, and `locales/build_translations.py` builds `translations.py` (`build.ps1` does this automatically and fails if a translation is missing or a `{placeholder}` doesn't match). Native-speaker fixes are welcome.

## Files

| File | Purpose |
|---|---|
| `multilink.py` | core: proxy, balancer, PAC, adapters (also works as a CLI) |
| `ifstats.py` | adapter traffic counters (GetIfEntry2) |
| `multilink_app.py` | the app: window, tray, per-app routes, backup, game mode |
| `i18n.py`, `locales/` | translations |
| `setup_app.py` | installer |
| `build.ps1` | PyInstaller build (and signing, if a certificate is provided) |
