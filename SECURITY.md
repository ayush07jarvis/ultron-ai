# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in ULTRON, please **do not** open a public GitHub issue with exploit details or credentials.

Instead, report it privately via GitHub Security Advisories (`Security` → `Advisories` → `Report a vulnerability` on this repository) and include:
- A concise description of the issue and affected files
- Steps to reproduce (redacting any personal tokens or emails)
- Potential impact

## ULTRON's Local-First Security Model

1. **OS-Native Credential Storage (`core/secrets.py`):**
   - Secrets (app passwords, API keys) are stored in **Windows Credential Manager** via `keyring` under the `"ULTRON"` service namespace (`os.environ` / `.env` is supported only as a fallback).
   - Secret values are never logged, returned in HUD/Settings API responses, or printed by `main.py --doctor`.
2. **Isolated Browser Profiles:**
   - Optional browser integrations (such as WhatsApp Web via Playwright) use an isolated profile under `%LOCALAPPDATA%\ULTRON\profiles\`.
   - ULTRON never reads your personal Chrome or Edge user data directories or cookies.
3. **Safe Dry-Run by Default (`COMMS_DRY_RUN`):**
   - Outbound communication channels default to `COMMS_DRY_RUN=true` (and `--demo` forces dry-run) so external messages/calls are not sent without explicit opt-in.
4. **Destructive Action Guardrails:**
   - Tier 2/3 tools and UI actions containing destructive keywords (`delete`, `remove`, `uninstall`, `format`, `buy`, `purchase`, `pay`, `send`, `transfer`, `shutdown`, `reset`) require confirmation before execution.
   - Emergency routine abort is always available via **`Ctrl+Alt+X`**, the HUD **ABORT** button, or voice barge-in (`"stop"` / `"abort"`).
