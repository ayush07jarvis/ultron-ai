# Contributing to ULTRON

Thanks for helping build ULTRON! Follow these guidelines so every contribution stays zero-config, Windows-safe, and secret-free.

## Development Setup (`uv`)

```powershell
git clone https://github.com/ayush07jarvis/ultron-ai.git
cd ultron-ai
.\install.ps1 -SkipLaunch -NoShortcut
```

Or manually with `uv`:

```powershell
uv python install (Get-Content .python-version -Raw).Trim()
uv venv .venv --python (Get-Content .python-version -Raw).Trim()
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

## Running Tests & Linting

```powershell
# Lint
uv tool run ruff check .

# Targeted or full tests
.venv\Scripts\python.exe -m pytest -q

# System doctor (safe, never prints secrets)
.venv\Scripts\python.exe main.py --doctor
```

## Adding a New Tool or Routine Safely

1. **Zero mandatory API keys:** ULTRON must boot cleanly with no `.env` file. Any external integration must fail gracefully when unconfigured and never raise during startup.
2. **Secrets belong in `core/secrets.py`:** Use `get_secret()` / `set_secret()` (`keyring` with `.env` fallback). Never store secrets in `data/user_prefs.json` or return them from API endpoints or `doctor.py`.
3. **Destructive actions need confirmation:** Classify file deletions, external sends, purchases, or process kills as `tier=2` (or use `DESTRUCTIVE_KEYWORDS` guards) and respect `COMMS_DRY_RUN=true`.
4. **Tests:** Add `pytest` unit tests mocking external network calls, subprocesses, and GUI automation (`pywinauto` / `pyautogui` / `mss`).
5. **Pre-PR audit:** Run `.\scripts\audit_repo.ps1` to verify no secrets or local profiles are staged.
