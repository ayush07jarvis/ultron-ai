# ULTRON agent notes

## Project
- Windows desktop assistant (Python). Main entry: `main.py`. Core logic: `core/`, voice: `voice/`, HUD: `ui/`.
- Prefer native packaged run: `.\dist\ULTRON.exe`. Dev run only when requested.
- Never read/print/commit `.env` or any secret keys. `*.env` ignored except `.env.example`.

## Working rules
- Keep changes small and consistent with existing style; preserve existing features.
- Run targeted verification (`python -m pytest -q`, `python main.py --doctor`, or specific smoke tests) after fixes.
- For LLM/config issues, diagnose without exposing secrets (mask values).

## Caveman skills (installed)
- Use `caveman`/`ultracave` for terse coding replies when useful.
- Use `investigate-first` for ambiguous bugs/regressions; `surgical-patch` for narrow fixes; `safe-refactor` for behavior-preserving refactors; `verify-and-stop` for validation-only checks.
- Use `caveman-review` for compressed reviews and `caveman-commit` for commit messages.
