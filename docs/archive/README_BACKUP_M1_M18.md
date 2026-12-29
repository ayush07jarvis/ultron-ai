# ULTRON — Full Backup / Recovery README (Milestones 1–18)

> Backup reference for the ULTRON desktop assistant codebase.
> Purpose: if files/config/workflow are corrupted or lost, this document describes how the system is built, how to run it, what each milestone added, and where to restore/verify functionality.
>
> **Security:** Never commit or paste real secrets (`.env`, API keys, tokens, PINs). `.env` is gitignored; use `.env.example` as template.

---

## 1) Project Snapshot

- **Project:** ULTRON (local Windows-first JARVIS-style desktop assistant)
- **Entry point:** `main.py`
- **UI:** FastAPI + static HUD (`ui/server.py`, `ui/static/index.html`)
- **Core agent:** `core/agent.py`
- **Voice:** `voice/` (wake/PTT, VAD/STT, TTS, barge-in, voiceprint)
- **Tools:** `tools/` (registry + modular tool packs)
- **Memory/state:** SQLite in `data/` (`memory/`, `data/ultron.db`)
- **Tests:** `pytest` suite in `tests/` + `tests/eval_ultron.py`
- **Packaged EXE:** `dist/ULTRON.exe` (PyInstaller, non-console)

### Quick run (preferred packaged)
```powershell
cd D:\ULTRON
.\dist\ULTRON.exe
```

### Dev run (only when needed)
```powershell
cd D:\ULTRON
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

### Useful modes/commands
```powershell
python main.py --text          # text-only mode
python main.py --doctor        # system diagnostics (no secrets printed)
python -m pytest -q            # test suite
python tests/eval_ultron.py    # offline evaluation scenarios
```

---

## 2) Recovery Checklist (if corrupted)

1. **Restore source files** from git/backup (see file map below).
2. **Recreate venv** and install deps:
   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Restore `.env` from `.env.example`** (do NOT copy secrets into docs/git).
4. **Ensure runtime dirs exist** (auto-created): `data/`, `workspace/`, `.ultron_trash/`.
5. **Run doctor**: `python main.py --doctor` (fix only failing required items).
6. **Run tests**: `python -m pytest -q` and `python tests/eval_ultron.py`.
7. **Start app**: `.\dist\ULTRON.exe` (or `python main.py`).
8. If packaged EXE is broken/missing, rebuild:
   ```powershell
   python -m PyInstaller --noconfirm --clean ULTRON.spec
   ```

---

## 3) Architecture (High Level)

```text
                           +---------------------------+
                           |      HUD (FastAPI/SSE)    |
                           |  Orb/Eyes + Artifacts     |
                           |  Confirm / Privacy / DND  |
                           |  Settings / Telemetry     |
                           +-------------+-------------+
                                         |
                                     Event Bus
                                         |
+-----------+      +--------------------+--------------------+      +------------------+
| Voice I/O | ---> |              Core Agent                 | ---> |  Tool Registry   |
| Wake/PTT  |      | fast-lane + LLM tool loop + fallbacks   |      |  (Tiered tools)  |
| VAD/STT   | <--- | state machine + safety + telemetry      | <--- | system/web/files |
| TTS/SFX   |      +----+-----------+-----------+------------+      | memory/missions  |
+-----------+           |           |           |                   | comms/calls/ig   |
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

### Core runtime pieces
- `core/agent.py` — request handling, fast-lane commands, LLM loop, tool calls, telemetry, offline failover.
- `core/state.py` — assistant state machine (`IDLE/LISTENING/THINKING/SPEAKING/...`).
- `core/event_bus.py` — pub/sub events between voice/UI/tools.
- `core/safety.py` — Tier 1/2/3 policy + confirmation resolution (multi-channel).
- `core/doctor.py` — diagnostics for env/LLM/audio/tts/voiceprint/ollama/telegram/email/telephony/IG/WhatsApp/MCP.
- `ui/server.py` — FastAPI app, SSE events, status/settings APIs, webhooks.
- `ui/static/index.html` — HUD frontend (orb/eyes, settings, telemetry, call pill).

---

## 4) Safety Model (critical)

### Tool risk tiers
- **Tier 1:** safe/read-only/local-low-risk actions (auto-run).
- **Tier 2:** sensitive actions (confirmation required; voice/HUD/Telegram/phone-call depending on context).
- **Tier 3:** high-risk/destructive/external-public actions (strict confirmation path).

### Confirmation channels (Milestone 16+)
- HUD confirmation (`/api/confirm/{id}`)
- Voice confirmation (voice loop)
- Telegram approval (bridge)
- **Call-Me-To-Verify** (Twilio call to owner, PIN required, AMD voicemail rejection, timeout/deny safety)

**Atomic rule:** first valid resolution wins (`resolved_via` logged), others ignored.

### Inbound call sandbox
- External inbound callers are handled in a sandboxed conversational flow.
- Inbound callers must **never** trigger Tier 2/3 PC-control tools.

### Comms safety
- `COMMS_DRY_RUN=true` prevents real external sends/calls/posts/DMs.
- Email reply/send, WhatsApp send, IG comment/DM are Tier 2.
- IG publish is Tier 3.
- Unsaved-number calling uses Tier 3 tool path.

---

## 5) Configuration / Secrets

### Files
- `.env` — local secrets/config (gitignored, **never commit**)
- `.env.example` — safe placeholders/template
- `data/user_prefs.json` — non-secret HUD/runtime preferences
- `mcp_servers.json` — MCP server config (no secrets committed)
- `protocols.json` — voice protocol definitions

### Important env groups
- **LLM:** `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_TOKENS`
- **Voice/UI:** `ASSISTANT_NAME`, `WAKE_WORD`, `VOICE_NAME`, `STT_MODEL`, `MIC_DEVICE`, `SPEAKER_DEVICE`, etc.
- **Voiceprint:** `VOICEPRINT_MODE`, `VOICEPRINT_THRESHOLD`, `VOICEPRINT_PATH`
- **Telegram:** `ULTRON_TELEGRAM_TOKEN`, `ULTRON_ALLOWED_TELEGRAM_IDS`
- **Offline/Ollama:** `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OFFLINE_CHECK_URL`
- **Email (M15):** `SMTP_*`, `IMAP_*`, `EMAIL_POLL_INTERVAL_SEC`, `COMMS_DRY_RUN`
- **Telephony (M16):** `TWILIO_*`, `OWNER_PHONE_NUMBER`, `PUBLIC_WEBHOOK_BASE_URL`, `ULTRON_VERIFY_PIN`, `CALL_VERIFY_ENABLED`, `CALL_VERIFY_DELAY_SEC`, `AWAY_IDLE_SEC`, `CALL_ANSWER_MODE`
- **Instagram/WhatsApp (M17):** `IG_ACCESS_TOKEN`, `IG_USER_ID`, `IG_GRAPH_VERSION`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`

---

## 6) Milestone-by-Milestone Recovery Map (1–18)

## Milestone 1 — Foundation / Core Assistant
**Goal:** Base assistant runtime, config, agent loop, tool registry, memory, CLI modes.
- Core startup/runtime: `main.py`, `config.py`
- Agent/state/events: `core/agent.py`, `core/state.py`, `core/event_bus.py`
- Registry/tools: `tools/registry.py`, `tools/system_tools.py`, `tools/memory_tools.py`, `tools/app_tools.py`, `tools/web_media_tools.py`
- Memory: `memory/store.py` (facts/turns/episodes in SQLite)
- Basic tests: `tests/test_smoke.py` (and early tests)

## Milestone 2 — Voice Pipeline
**Goal:** Wake word / PTT / VAD / STT / TTS / barge-in voice loop.
- `voice/loop.py`, `voice/vad_stt.py`, `voice/tts.py`, `voice/audio.py`, `voice/wake.py`
- Hotkey/PTT, listen window, speech capture, spoken responses
- Graceful fallback when mic/voice deps unavailable

## Milestone 3 — Productivity + Email Send (initial)
**Goal:** Timers/reminders and SMTP email send tool.
- `tools/productivity_tools.py` (`set_timer`, `cancel_all_timers`, `add_reminder`, `list_reminders`, `send_email`)
- Focus-shield aware proactive alerts (later integrated)

## Milestone 4 — Vision / Screen / Workspace Utilities
**Goal:** Screen/vision-related tools and workspace-safe file operations.
- `tools/vision_tools.py`, `tools/workspace_tools.py`
- Workspace sandboxing and safe file actions (soft-delete/undo later)

## Milestone 5 — Protocols / Watchdogs / RAG / MCP
**Goal:** Voice protocols, watchdogs, workspace RAG, MCP supervisor integration.
- Protocols: `tools/protocols.py`, `protocols.json`
- Watchdogs: `tools/watchdogs.py`
- RAG: `tools/rag_tools.py`
- MCP: `core/mcp_client.py`, `core/mcp_supervisor.py`, `mcp_servers.json`
- Skill forge (protocol automation support): `tools/skill_forge.py`

## Milestone 6 — HUD / SSE UI
**Goal:** Desktop HUD with live state/events, artifacts, confirmations.
- `ui/server.py`, `ui/static/index.html`
- SSE event stream, status endpoints, confirmation UI

## Milestone 7 — Voiceprint Lock
**Goal:** Speaker verification for wake/confirm security modes.
- `voice/voiceprint.py`
- `--enroll-voice` flow in `main.py`
- Modes: `off/confirm_only/strict/auto`

## Milestone 8 — Telegram Bridge
**Goal:** Remote chat/control/confirmation bridge.
- `core/telegram_bridge.py`
- Allowed IDs/token config; approval routing

## Milestone 9 — Offline Core / Failover
**Goal:** Connectivity monitor + local Ollama fallback.
- `core/offline.py` / connectivity handling in agent
- Ollama config (`OLLAMA_*`) and failover route

## Milestone 10 — Missions (DAG/background)
**Goal:** Background mission planning/execution/resume/cancel.
- `core/missions.py`, `tools/mission_tools.py`
- Mission state persistence and progress events

## Milestone 11 — Activity Timeline + Privacy
**Goal:** Local activity timeline/snapshots with privacy controls.
- `memory/timeline.py`, `tools/timeline_tools.py`, `memory/episodic.py`
- Privacy mode block for screenshot/vision capture

## Milestone 12 — Daily Briefing
**Goal:** First-wake daily briefing (reminders/missions/health).
- `core/briefing.py`, `tools/briefing_tools.py`

## Milestone 13 — Focus Shield
**Goal:** DND/focus suppression for non-urgent proactive alerts.
- `core/focus_shield.py`
- Integrations in productivity/watchdogs/briefing/events

## Milestone 14 — Doctor + Live Settings + Polish
**Goal:** System doctor, persisted non-secret prefs, settings drawer, UX/runtime polish.
- `core/doctor.py`, `core/user_prefs.py`
- HUD settings endpoints (`/api/settings`) and drawer controls
- Latency/stability fixes (LLM timeout/max tokens/model tuning, STT defaults)

## Milestone 15 — Unified Contacts + Full Two-Way Email Hub
**Goal:** Contact book + IMAP/SMTP inbox management + VIP email watcher.
- `memory/contacts.py` — contact CRUD/fuzzy search/resolve
- `tools/contact_tools.py` — contact tools
- `tools/email_tools.py` — list/search/read/summarize/reply/archive/send (IMAP+SMTP), dry-run
- `core/email_watcher.py` — VIP/unread polling alerts (Focus Shield aware)
- `core/doctor.py` email check
- Tests: `tests/test_milestone15.py`

## Milestone 16 — AI Telephony + Call-Me-To-Verify
**Goal:** Twilio inbound/outbound calls and phone-call confirmation escalation.
- `core/telephony.py` — call store, Twilio REST/TwiML, inbound/outbound flows, summaries
- `core/escalation.py` — idle-aware escalation, verify PIN flow, AMD rejection
- `core/safety.py` — atomic multi-channel confirmation race (`resolved_via`)
- `tools/call_tools.py` — make/list/transcript/answer-mode tools
- `ui/server.py` — Twilio webhooks + call APIs
- Tests: `tests/test_milestone16.py`

## Milestone 17 — Instagram + WhatsApp (Official Meta APIs)
**Goal:** Official IG Graph + WhatsApp Cloud integrations.
- `tools/instagram_tools.py` — profile/posts/comments/messages/draft/reply/dm/publish (Tiered)
- `tools/whatsapp_tools.py` — send + webhook verify/receive (owner-only chat path)
- Webhooks in `ui/server.py` (`/webhooks/whatsapp`)
- Tests: `tests/test_milestone17.py`

## Milestone 18 — Unified Comms Hub + HUD/Doctor/Eval/README
**Goal:** One-command comms digest, smart routing, HUD call controls/settings, doctor/eval/docs.
- `core/comms_hub.py`, `tools/comms_tools.py` — `get_comms_digest`, `send_message_smart`
- `core/briefing.py` — comms highlights in daily briefing
- `core/user_prefs.py` + `ui/server.py` + `ui/static/index.html` — call verify settings and CALL ACTIVE/HANG UP HUD
- `core/doctor.py` — telephony/IG/WhatsApp checks
- `tests/eval_ultron.py` — offline scenarios for M15-M17
- `README.md` — setup guides

---

## 7) API / Webhook Surface (important for recovery)

### HUD/API
- `GET /` — HUD UI
- `GET /api/status` — runtime status (state/connectivity/privacy/focus/call/settings)
- `GET/POST /api/settings` — live non-secret settings
- `POST /api/confirm/{id}` — confirm/deny action
- `GET /api/calls`, `GET /api/calls/{id}`, `POST /api/calls/hangup`
- Other existing endpoints: telemetry, timeline, focus report, privacy, missions, mcp status, shutdown, etc.

### Twilio Webhooks (M16)
- `POST /webhooks/twilio/inbound`
- `POST /webhooks/twilio/inbound/{call_id}/gather`
- `POST /webhooks/twilio/outbound/{call_id}`
- `POST /webhooks/twilio/outbound/{call_id}/gather`
- `POST /webhooks/twilio/status/{call_id}`
- `POST /webhooks/twilio/verify/{confirm_id}`
- `POST /webhooks/twilio/verify/{confirm_id}/gather`
- `POST /webhooks/twilio/verify-status/{confirm_id}`

### WhatsApp Webhooks (M17)
- `GET /webhooks/whatsapp` (verification challenge)
- `POST /webhooks/whatsapp` (incoming messages)

---

## 8) Data / Local Storage

- `data/ultron.db` — main SQLite DB (memory, contacts, missions, timeline, telemetry, calls, etc.)
- `data/user_prefs.json` — non-secret UI/runtime prefs
- `data/voiceprint.npy` — local voiceprint embedding (if enrolled)
- `workspace/` — sandboxed workspace files
- `.ultron_trash/` — soft-deleted files (recoverable via undo tool)

**Privacy:** timeline/activity/episodic/telemetry data is local to the machine.

---

## 9) Testing & Verification

### Main commands
```powershell
python -m pytest -q
python tests/eval_ultron.py
python main.py --doctor
```

### Current known non-regression note
- A pre-existing UI redesign test may fail if HUD markup changed: `tests/test_milestone6.py::test_hud_static_route_integrity` expects legacy `id="orb"`.
- Milestone 15–18 tests added: `tests/test_milestone15.py`, `tests/test_milestone16.py`, `tests/test_milestone17.py`.

---

## 10) Rebuild / Packaging

### PyInstaller
- Spec: `ULTRON.spec` (non-console)
- Build:
```powershell
python -m PyInstaller --noconfirm --clean ULTRON.spec
```
- Output: `dist/ULTRON.exe`

### Notes
- App loads `.env` from app base/cwd/exe-dir candidates (fixed for packaged launch path).
- Frozen mode redirects stdio/logging safely to `data/ultron_runtime.log`.

---

## 11) Minimal “If Broken” Triage (fast)

- **"LLM not configured"**: check `.env` exists in project root; verify `LLM_API_KEY/LLM_BASE_URL/LLM_MODEL`; run `python main.py --doctor`.
- **Slow responses**: lower `LLM_MAX_TOKENS`, use faster model, keep `STT_MODEL=tiny.en/base.en`, reduce context (already tuned).
- **No voice**: check mic/speaker devices, run doctor audio/TTS, use `--text`.
- **Comms not working**: set `COMMS_DRY_RUN=true` first; verify provider creds/webhooks; check doctor.
- **Twilio verify not firing**: ensure `CALL_VERIFY_ENABLED=true`, owner number/PIN/webhook base set, tunnel reachable.
- **No UI**: run packaged exe from project root; check `data/ultron_runtime.log`.

---

## 12) File Map (key)

```text
main.py
config.py
.env.example
README.md
docs/archive/README_BACKUP_M1_M18.md
mcp_servers.json
protocols.json

core/
  agent.py
  event_bus.py
  state.py
  safety.py
  doctor.py
  offline.py
  mcp_client.py
  mcp_supervisor.py
  focus_shield.py
  briefing.py
  missions.py
  telegram_bridge.py
  telephony.py
  escalation.py
  comms_hub.py
  email_watcher.py
  user_prefs.py

memory/
  store.py
  contacts.py
  episodic.py
  timeline.py
  telemetry.py

voice/
  loop.py
  vad_stt.py
  tts.py
  wake.py
  voiceprint.py
  audio.py

tools/
  registry.py
  system_tools.py
  memory_tools.py
  app_tools.py
  web_media_tools.py
  vision_tools.py
  workspace_tools.py
  productivity_tools.py
  contact_tools.py
  email_tools.py
  call_tools.py
  instagram_tools.py
  whatsapp_tools.py
  comms_tools.py
  mission_tools.py
  timeline_tools.py
  briefing_tools.py
  protocols.py
  watchdogs.py
  rag_tools.py
  skill_forge.py

ui/
  server.py
  static/index.html

tests/
  test_milestone15.py
  test_milestone16.py
  test_milestone17.py
  eval_ultron.py
  ... (M1-M14 tests)
```

---

## 13) Backup Notes

- This file is intended as a **human recovery guide**. It complements (not replaces) git history and code.
- If restoring after corruption: restore code + `.env.example` + this file first, then recreate `.env` locally.
- For exact behavior, trust code + tests; this README documents the intended system layout and milestone capabilities.
