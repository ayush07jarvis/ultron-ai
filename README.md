# ULTRON (Desktop AI Assistant)

Local JARVIS-style voice + vision + desktop automation assistant (Python 3.11+, Windows-first).

## Milestones implemented (M1–M14)–M13)
- **M1:** Core engine, config, event bus, state machine, SQLite memory, fast local intent lane, LLM tool loop, text mode
- **M2:** Voice pipeline (wake word transcript trigger, Ctrl+Shift+Space PTT, VAD+STT, barge-in, 60s active window, Edge-TTS streaming, SFX/voice volume, optional Ultron DSP, Windows audio ducking)
- **M3:** Desktop tools, screen vision, workspace sandbox + soft-delete, productivity timers/reminders/email, 3-tier safety gate
- **M4:** FastAPI + SSE Spatial HUD (Acoustic Neural Orb, artifacts, confirmation card, audio controls), pywebview/browser fallback
- **M5:** Voice protocols, watchdogs, workspace RAG, MCP auto-discovery, smoke e2e test
- **M6:** ORB/EYES HUD switcher + procedural PK Pendant / Chrono Web Audio (no binary assets)
- **M7:** Voiceprint lock (enrollment + confirm/strict modes) + HUD voice-lock status
- **M8:** Telegram remote bridge (text/voice, allowlist, confirmations, media) + thread-safe safety approvals
- **M9:** Offline local-model failover (Ollama) + latency telemetry HUD drawer (`[T]`)
- **M10:** Long-running mission system (background DAG steps, pause/resume/cancel, approvals, HUD mission cards)
- **M11:** Privacy-first activity timeline (local SQLite, retention, sensitive-app blocklist) + episodic memory + privacy mode
- **M12:** Voice Skill/Protocol Forge (create/update/delete validated protocols), self-healing MCP supervisor, smart daily briefing
- **M13:** Ambient Focus Shield (DND/fullscreen/call detection + catch-up digest), optional system tray controls, standalone eval harness
- **M14:** System Doctor diagnostics, live HUD [S] SETTINGS drawer (persisted non-secret runtime prefs), silent Windows launcher + Startup auto-start scripts

## Setup
```powershell
cd D:\ULTRON
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env   # optional (create .env manually if missing)
```

Edit `.env` as needed:
- `LLM_API_KEY` (required for cloud LLM/vision responses; fast local commands still work without it)
- `LLM_BASE_URL` / `LLM_MODEL` for OpenAI-compatible providers
- Optional: Tavily/Brave/SMTP/Spotify/Telegram/Ollama credentials

## Run / Command Reference
```powershell
# Default: HUD (native pywebview window, fallback to browser)
python main.py

# HUD in browser
python main.py --browser

# Text mode (safe CLI)
python main.py --text

# Voice mode (wake word/PTT/VAD/TTS)
python main.py --voice

# HUD with optional system tray controls (pystray/Pillow)
python main.py --tray
python main.py --browser --tray

# Enroll voiceprint (4 phrases, local only)
python main.py --enroll-voice

# System Doctor diagnostics (no secrets printed)
python main.py --doctor
```

HUD URL (browser mode): `http://127.0.0.1:8765`

## HUD Settings (`[S] SETTINGS`)
- Open the HUD and click **`[S] SETTINGS`** for live runtime preferences (saved to `data/user_prefs.json`, non-secret; `.env` is never modified).
- Voice & Audio: TTS voice (`en-US-ChristopherNeural`, `en-GB-RyanNeural`, `en-US-GuyNeural`, `en-US-AriaNeural`), speech rate, Ultron DSP FX + depth, listen window (15–120s), mic/speaker device.
- Security & Focus: voiceprint mode (`off` / `confirm_only` / `strict`), Privacy Mode, Focus Shield, Daily Briefing.
- HUD Behavior: default visual mode (`wake` / `orb` / `eyes`) and Auto-Tuck on standby.
- `wake` mode shows the Orb at 15fps in IDLE, then ignites Ultron Eyes on wake/active states and seals back on standby.

## Windows silent auto-start (`scripts/`)
```powershell
# Silent launcher (no console window). Uses .venv\Scripts\pythonw.exe when present, else pythonw.exe.
wscript.exe .\scripts\launch_ultron.vbs

# Install current-user Startup shortcut (no admin)
powershell -ExecutionPolicy Bypass -File .\scripts\install_autostart.ps1

# Remove Startup shortcut
powershell -ExecutionPolicy Bypass -File .\scripts\uninstall_autostart.ps1
```

## Voice controls
- Wake word: `ultron` (transcript-based; includes common STT mishearing aliases)
- Push-to-talk: `Ctrl+Shift+Space`
- After speaking, ULTRON stays in a 60-second listening window
- Say `standby` to return to idle immediately
- Barge-in: speaking while ULTRON is talking cancels TTS (voiceprint-gated in strict mode)
- Fast local voice commands include: time/date, system stats, volume/brightness, open app, privacy mode on/off, focus shield/DND on/off, daily briefing, focus report, standby

## Safety tiers
- **Tier 1 (auto):** read-only/stats/search/screenshots/media playback, local timeline/briefing queries
- **Tier 2 (voice "sure/yes" or HUD Allow):** file writes/moves/soft-delete, close process, send email, run/create/update/delete protocol, MCP tool calls
- **Tier 3 (HUD Allow only):** reserved for destructive/system-shell class actions (voice approval blocked)

## Tests / Eval
```powershell
# Full regression suite
python -m pytest -q

# Smoke e2e
python -m pytest tests/test_smoke_e2e.py -q

# Standalone benchmark/eval harness (25+ mocked offline scenarios, exits non-zero on regression)
python tests/eval_ultron.py
```

## .env / Config Reference
| Key | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `openai` | LLM provider label |
| `LLM_BASE_URL` | empty | OpenAI-compatible base URL |
| `LLM_API_KEY` | empty | Cloud LLM API key |
| `LLM_MODEL` | `gpt-4o-mini` | Cloud model name |
| `ASSISTANT_NAME` | `ULTRON` | Assistant name |
| `WAKE_WORD` | `ultron` | Wake word |
| `VOICE_NAME` | `en-US-ChristopherNeural` | Edge-TTS voice |
| `WORKSPACE_DIR` | `./workspace` | Sandboxed workspace root |
| `ENABLE_VOICE` / `ENABLE_UI` / `ENABLE_MCP` | `true/true/false` | Feature toggles |
| `REQUIRE_CONFIRMATION` | `true` | Safety confirmations |
| `WAKE_WORD_ENABLED` | `true` | Enable wake-word listening |
| `PTT_HOTKEY` | `ctrl+shift+space` | Push-to-talk hotkey |
| `LISTEN_WINDOW_SECONDS` | `60` | Active listen window |
| `SFX_VOLUME` / `VOICE_VOLUME` / `FX_ENABLED` | `0.35/0.85/false` | Audio settings |
| `MIC_DEVICE` | empty | Optional mic device selector |
| `STT_MODEL` | `small.en` | faster-whisper model |
| `DUCK_VOLUME` | `0.15` | Windows duck volume |
| `VOICEPRINT_MODE` | `auto` | `auto/off/confirm_only/strict` |
| `VOICEPRINT_THRESHOLD` | `0.78` | Voiceprint similarity threshold |
| `VOICEPRINT_PATH` | `./data/voiceprint.npy` | Local voiceprint file |
| `ULTRON_TELEGRAM_TOKEN` | empty | Telegram bot token |
| `ULTRON_ALLOWED_TELEGRAM_IDS` | empty | Comma-separated allowed Telegram user IDs |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local Ollama endpoint |
| `OLLAMA_MODEL` | `llama3.2` | Local failover model |
| `OFFLINE_CHECK_URL` | `https://www.gstatic.com/generate_204` | Connectivity probe URL |
| `OFFLINE_CHECK_TIMEOUT_SECONDS` | `2.0` | Probe timeout |
| `TIMELINE_ENABLED` | `true` | Activity timeline sampling |
| `TIMELINE_INTERVAL_SECONDS` | `7` | Sampling interval |
| `TIMELINE_RETENTION_HOURS` | `24` | Local retention window |
| `DAILY_BRIEFING_ENABLED` | `true` | First-wake daily briefing |
| `FOCUS_SHIELD_ENABLED` | `true` | Focus shield auto-detection |
| `FOCUS_SHIELD_PROCESSES` | `zoom.exe,ms-teams.exe,...` | Call/app process names for DND auto-hold |
| `TAVILY_API_KEY` / `BRAVE_API_KEY` | empty | Web search providers |
| `SPOTIFY_*` | empty | Spotify integration |
| `SMTP_*` | empty | Email sending |

## Architecture (high level)
```text
                           +---------------------------+
                           |      HUD (FastAPI/SSE)    |
                           |  Orb/Eyes + Artifacts     |
                           |  Confirm / Privacy / DND  |
                           +-------------+-------------+
                                         |
                                     Event Bus
                                         |
+-----------+      +--------------------+--------------------+      +------------------+
| Voice I/O | ---> |              Core Agent                 | ---> |  Tool Registry   |
| Wake/PTT  |      | fast-lane + LLM tool loop + fallbacks   |      |  (Tiered tools)  |
| VAD/STT   | <--- | state machine + safety + telemetry      | <--- | system/web/files |
| TTS/SFX   |      +----+-----------+-----------+------------+      | memory/missions  |
+-----------+           |           |           |                   | protocols/mcp    |
                        |           |           |                   +--------+---------+
                        |           |           |                            |
                +-------v--+  +-----v-----+ +---v-----------+        +-------v--------+
                | Memory   |  | Safety    | | Missions      |        | MCP Supervisor |
                | facts +  |  | Tier 1-3  | | DAG/background|        | health/backoff |
                | episodes |  | approvals | | resume/cancel |        +----------------+
                +----------+  +-----------+ +---------------+
                        |
        +---------------+----------------+
        |                                |
+-------v---------+            +---------v----------+
| Timeline/Privacy|            | Focus Shield       |
| local activity  |            | DND/fullscreen/call|
| blocklist+report|            | hold + digest      |
+-----------------+            +--------------------+
```

## Notes
- Optional integrations degrade gracefully when missing (no mic, no API keys, no pycaw/pywebview/pystray, no MCP servers).
- Workspace file tools are sandboxed to `./workspace`.
- Deletes are soft-deleted into `./.ultron_trash/` and can be restored with `undo_last_delete`.
- MCP servers are configured in `mcp_servers.json` (empty by default).
- Voice protocols are configured in `protocols.json`.
- Local activity/episodic/telemetry data stays in local SQLite (`./data/ultron.db`).


## Omnichannel Comms (Milestones 15-18)

All comms channels are optional and fail gracefully when unconfigured. Use `COMMS_DRY_RUN=true` to test safely (no real sends/calls).

### Email (Gmail App Password / IMAP+SMTP)
1. Enable 2-Step Verification on the Google account.
2. Create a Google **App Password** (Mail) and use it as `IMAP_PASSWORD` / `SMTP_PASSWORD` (do not use your real Google password).
3. Set in `.env`:
   - `IMAP_HOST=imap.gmail.com`, `IMAP_PORT=993`, `IMAP_USER=you@gmail.com`, `IMAP_PASSWORD=<app password>`
   - `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER=you@gmail.com`, `SMTP_PASSWORD=<app password>`, `SMTP_FROM=you@gmail.com`
4. Optional VIP polling: `EMAIL_POLL_INTERVAL_SEC=120` (0 disables).

### Twilio Voice + Call-Me-To-Verify
1. Create a Twilio account and a voice-capable phone number.
2. Expose local ULTRON webhooks publicly (Twilio must reach them): `ngrok http 8765` or Cloudflare Tunnel.
3. Set in `.env`: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `OWNER_PHONE_NUMBER`, `PUBLIC_WEBHOOK_BASE_URL=https://<your-tunnel>`, `ULTRON_VERIFY_PIN`.
4. Configure Twilio Voice webhook (incoming call) to `POST {PUBLIC_WEBHOOK_BASE_URL}/webhooks/twilio/inbound`.
5. Enable escalation: `CALL_VERIFY_ENABLED=true`, `CALL_VERIFY_DELAY_SEC=25`, `AWAY_IDLE_SEC=120`.
6. On verify calls, ULTRON requires PIN approval (DTMF `1` + PIN, or speech "approve <PIN>") and rejects voicemail (AMD) / wrong PIN / timeout.

### Meta Instagram (Official Graph API only)
1. Use an Instagram Business/Creator account connected to a Meta app with Instagram Graph permissions.
2. Generate a token and set `IG_ACCESS_TOKEN` and `IG_USER_ID` (and `IG_GRAPH_VERSION` if needed).
3. ULTRON uses only the official Graph API (no password-scraping libs). Posting requires a public image URL.

### WhatsApp Cloud API (optional)
1. Configure Meta WhatsApp Cloud API and set `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`.
2. Point webhook to `GET/POST {PUBLIC_WEBHOOK_BASE_URL}/webhooks/whatsapp`.
3. Only `OWNER_PHONE_NUMBER` can chat with ULTRON over WhatsApp; other inbound messages are logged.

### HUD / Doctor
- `[S] SETTINGS` includes Call-Me-To-Verify toggle, delay, and inbound call mode.
- HUD shows a `CALL ACTIVE` pill with Hang Up when a call is active.
- `python main.py --doctor` checks Email/Twilio/Instagram/WhatsApp config reachability (WARN/NOT CONFIGURED, non-fatal; no secrets printed).
