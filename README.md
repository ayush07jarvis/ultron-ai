# ULTRON (Desktop AI Assistant)

Local JARVIS-style voice + vision + desktop automation assistant (Python 3.11+).

## Milestones implemented
- **M1:** Core engine, config, event bus, state machine, SQLite memory, fast local intent lane, LLM tool loop, text mode
- **M2:** Voice pipeline (wake word transcript trigger, Ctrl+Shift+Space PTT, VAD+STT, barge-in, 60s active window, streaming Edge-TTS, SFX/voice volume, optional Ultron DSP, Windows audio ducking)
- **M3:** Desktop tools, screen vision, workspace sandbox + soft-delete, productivity timers/reminders/email, 3-tier safety gate
- **M4:** FastAPI + SSE Spatial HUD (Acoustic Neural Orb, artifacts, confirmation card, audio controls), pywebview/browser fallback
- **M5:** Voice protocols, watchdogs, workspace RAG, MCP auto-discovery, smoke e2e test

## Setup
`powershell
cd D:\ULTRON
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
`

Edit .env as needed:
- LLM_API_KEY (required for LLM/vision responses; fast local commands still work without it)
- LLM_BASE_URL / LLM_MODEL for OpenAI-compatible providers
- Optional: Tavily/Brave/SMTP/Spotify credentials

## Run
`powershell
# Default: HUD (native pywebview window, fallback to browser)
python main.py

# HUD in browser
python main.py --browser

# Text mode (safe CLI)
python main.py --text

# Voice mode (wake word/PTT/VAD/TTS)
python main.py --voice
`

HUD URL (browser mode): http://127.0.0.1:8765

## Voice controls
- Wake word: ultron (transcript-based)
- Push-to-talk: Ctrl+Shift+Space
- After speaking, ULTRON stays in a 60-second listening window
- Say standby to return to idle immediately
- Barge-in: speaking while ULTRON is talking cancels TTS

## Safety tiers
- **Tier 1 (auto):** read-only/stats/search/screenshots/media playback
- **Tier 2 (voice "sure/yes" or HUD Allow):** file writes/moves/soft-delete, close process, send email, run protocol
- **Tier 3 (HUD Allow only):** reserved for destructive/system-shell class actions (voice approval blocked)

## Tests
`powershell
python -m pytest -q
python -m pytest tests/test_smoke_e2e.py -q
`

## Notes
- Optional integrations degrade gracefully when missing (no mic, no API keys, no pycaw/pywebview, no MCP servers).
- Workspace file tools are sandboxed to ./workspace.
- Deletes are soft-deleted into ./.ultron_trash/ and can be restored with undo_last_delete.
- MCP servers are configured in mcp_servers.json (empty by default).
- Voice protocols are configured in protocols.json.
