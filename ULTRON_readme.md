# ULTRON

A local-first Windows AI desktop assistant that boots in under 60 seconds with **zero API keys required**. Voice, HUD, local app control, and safe dry-run workflows work out of the box, while optional integrations unlock strictly on demand with your permission.

[![CI](https://github.com/ayush07jarvis/ultron-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/ayush07jarvis/ultron-ai/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Zero-Config](https://img.shields.io/badge/Mode-Local--First%20%7C%20Zero--Config-brightgreen)

<!-- Demo GIF placeholder: record a 15–20s GIF showing voice wake + HUD + local control and save to docs/assets/demo.gif -->
<p align="center">
  <img src="docs/assets/demo.gif" alt="ULTRON Demo" width="760">
</p>

## Why ULTRON?

- **Zero-config core boot:** Launch immediately with no `.env` file and no paid API keys required.
- **Permission-gated auto-setup:** Every optional module lives behind explicit Allow / Skip cards in the HUD.
- **100% local privacy option:** Pair with Ollama for offline inference and local-only SQLite memory/telemetry.
- **Safe dry-run by default:** Outbound email/comms default to `COMMS_DRY_RUN=true` until you opt into live sends.
- **OS-native secret storage:** Credentials live in Windows Credential Manager via `keyring`, never plain-text API responses.

## Quick Start (No API Keys Required)

**Requirements:** Windows 10 or 11 (the installer automatically installs `uv` and Python `3.12.10`).

### Option A: One-Command Windows Installer (`uv`)

```powershell
git clone https://github.com/ayush07jarvis/ultron-ai.git; cd ultron-ai; .\install.ps1 -Demo
```

This installs `uv` (if missing), sets up Python `3.12.10` in `.venv`, creates a Desktop shortcut (`ULTRON.lnk`), runs `main.py --doctor`, and launches ULTRON in safe `--demo` mode.

### Option B: Manual Setup

```powershell
git clone https://github.com/ayush07jarvis/ultron-ai.git
cd ultron-ai
.\install.ps1 -SkipLaunch -NoShortcut
.\run.ps1
```

> [!TIP]
> **Try Safe Demo Mode (1 command):**
> ```powershell
> .\run.ps1 --demo
> ```
> Demo mode forces `COMMS_DRY_RUN=true` and enables safe testing with zero external accounts or real sends.

## Core vs. Optional Integrations

| Module | Works Out of the Box? | Setup Effort | How It Works |
| :--- | :--- | :--- | :--- |
| **Core** (HUD, voice/Edge-TTS, local app & system controls) | Yes | **Zero setup** | Runs locally on boot with no API keys |
| **Local AI via Ollama** | Optional | Opt-in from HUD Settings | Auto-installs via `winget` and pulls a local model — [Guide](docs/integrations/local-ai-ollama.md) |
| **Spotify & Media via Windows SMTC** | Optional | Opt-in from HUD Settings | Zero-auth play/pause/skip across Spotify, YouTube & VLC via `winrt-Windows.Media.Control` |
| **Private Email Hub (IMAP/SMTP + Keyring)** | Optional | Opt-in from HUD Settings | 2-field Gmail App Password wizard with live read-only test — [Guide](docs/integrations/gmail-imap.md) |
| **WhatsApp Web (Playwright)** | Optional | Opt-in from HUD Settings | Isolated on-demand browser profile, one-time QR pairing — [Guide](docs/integrations/whatsapp-web.md) |
| **1-Click Cloud Apps (Composio MCP)** | Optional | Opt-in from HUD Settings | Optional OAuth SaaS pack (Calendar, Drive, Notion, Slack, GitHub) — [Guide](docs/integrations/composio-mcp.md) |

## Desktop Automation, Discord & Voice Routines

- **Universal Windows Launcher (`open_app` / `open_file_or_folder`):** Indexes `Get-StartApps` UWP AUMIDs, Start Menu/Desktop `.lnk` shortcuts, Steam `.acf` games, and user folders (`Downloads`, `Desktop`, `Documents`, `Pictures`) with fuzzy matching.
- **4-Tier Desktop Automation:**
  1. **Tier 1:** Direct App / File / URI launcher (`tools/windows_launcher.py`)
  2. **Tier 2:** DPI-aware window focus & foreground-locked input (`tools/desktop_control.py`, `pyautogui.FAILSAFE = True`)
  3. **Tier 3:** Fast `pywinauto` UIA tree inspection (`tools/uia_inspector.py`)
  4. **Tier 4:** Lightweight `mss` active-window Set-of-Mark vision fallback (`tools/vision_fallback.py`)
- **ToS-Safe Discord Desktop Controller:** Join/leave VC, mute/deafen, toggle video/screenshare, answer/decline calls, open channels/DMs, send messages, search, and read screen (`tools/discord_desktop.py`) — zero API keys or self-bot tokens.
- **Multi-Step Voice Routines & Emergency Stop:** Includes starter routines (`Gaming Mode`, `Work Mode`, `Movie Mode`), live HUD progress/abort bar, **ROUTINES** Settings tab, voice `"stop"`/`"abort"`, and global **`Ctrl+Alt+X`** emergency abort hotkey (`core/routines.py`, `core/abort_hotkey.py`).
- **Deep Robotic Ultron Voice & STT Guessing:** `en-US-ChristopherNeural` with robotic pitch/resonance FX (`fx_enabled=true` by default), speaker-echo-safe voice loop, and phonetic/fuzzy STT normalization (`core/intent_normalizer.py`).

## Privacy & Security Model

1. **Windows Credential Manager (`keyring`):** Secrets are stored under the `ULTRON` service namespace and never returned in API responses or `doctor.py` output.
2. **Isolated browser profiles:** ULTRON never reads your personal Chrome or Edge cookies. On-demand sessions live in `%LOCALAPPDATA%\ULTRON\profiles\`.
3. **Dry-run by default:** Outbound messaging defaults to `COMMS_DRY_RUN=true` so nothing is sent accidentally.
4. **No required cloud broker:** Core features, local memory, and optional Ollama run directly on your machine.

## Diagnostics, Testing & Advanced `.env` Fallback

```powershell
# Run system diagnostics (redacts all secrets)
python main.py --doctor

# Run full test suite & linter
ruff check .
python -m pytest -q

# Run pre-public repo & history secret audit
.\scripts\audit_repo.ps1
```

<details>
<summary>Power Users: Manual .env Configuration</summary>

ULTRON still supports a traditional `.env` file as a fallback (keyring always takes precedence over `.env`). Copy `.env.example` to `.env` and fill only the keys you want to use:

```powershell
Copy-Item .env.example .env
notepad .env
```

All optional keys fail gracefully when left blank. Never commit `.env` to git.
</details>

## Contributing & License

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Licensed under the [MIT License](LICENSE).
