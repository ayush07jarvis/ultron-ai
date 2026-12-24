"""Multi-step Voice Routines & Cancellable Runner (Milestone 18).

Stores routines in data/user_prefs.json under "routines".
Supports:
- 3 editable starter routines (Gaming Mode, Work Mode, Movie Mode)
- Fuzzy alias matching ("squad up" -> "Gaming Mode")
- Pre-flight destructive step confirmation guard
- Thread-safe single-run lock + interruptible abort_event (wait & step checks)
- Graceful "skipped" handling for unconfigured optional integrations
- Live state snapshots emitted via EventBus ("routine_status")
"""
from __future__ import annotations

import asyncio
import copy
import difflib
import logging
import re
import threading
import time
import uuid
from typing import Any, Callable, Optional

from core.event_bus import EventBus
from core.user_prefs import UserPrefs
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

DESTRUCTIVE_KEYWORDS = (
    "delete",
    "remove",
    "uninstall",
    "format",
    "buy",
    "purchase",
    "pay",
    "send",
    "transfer",
    "shutdown",
    "reset",
)

DESTRUCTIVE_TOOLS = {
    "close_process",
    "send_email",
    "reply_to_email",
    "archive_or_mark_email",
    "discord_send_message",
    "delete_file",
}

BUILTIN_ROUTINE_TOOLS = {"wait", "speak", "media_pause", "check_unread_emails", "set_hud_mode"}


def default_starter_routines() -> dict[str, dict[str, Any]]:
    return {
        "gaming_mode": {
            "name": "Gaming Mode",
            "aliases": ["gaming mode", "start gaming", "squad up"],
            "description": "Focus Discord, join saved squad VC, pause background media, and confirm.",
            "steps": [
                {
                    "id": "open_discord",
                    "label": "Open / Focus Discord",
                    "tool": "open_app",
                    "args": {"query": "Discord"},
                    "delay_after_sec": 0.5,
                    "timeout_sec": 20.0,
                    "on_error": "continue",
                },
                {
                    "id": "join_vc",
                    "label": "Join Discord VC",
                    "tool": "discord_join_vc",
                    "args": {"channel_name": "squad"},
                    "delay_after_sec": 0.5,
                    "timeout_sec": 20.0,
                    "on_error": "continue",
                },
                {
                    "id": "pause_media",
                    "label": "Pause Media",
                    "tool": "media_pause",
                    "args": {},
                    "delay_after_sec": 0.3,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
                {
                    "id": "announce_gaming",
                    "label": "Announce Ready",
                    "tool": "speak",
                    "args": {"text": "Gaming mode ready."},
                    "delay_after_sec": 0.0,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
            ],
        },
        "work_mode": {
            "name": "Work Mode",
            "aliases": ["work mode", "start work", "focus work"],
            "description": "Open VS Code, mute Discord if running, check unread emails, and confirm.",
            "steps": [
                {
                    "id": "open_vscode",
                    "label": "Open VS Code",
                    "tool": "open_app",
                    "args": {"query": "Visual Studio Code"},
                    "delay_after_sec": 0.5,
                    "timeout_sec": 20.0,
                    "on_error": "continue",
                },
                {
                    "id": "mute_discord",
                    "label": "Mute Discord",
                    "tool": "discord_toggle_mute",
                    "args": {},
                    "delay_after_sec": 0.3,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
                {
                    "id": "check_emails",
                    "label": "Check Unread Emails",
                    "tool": "check_unread_emails",
                    "args": {"limit": 5},
                    "delay_after_sec": 0.3,
                    "timeout_sec": 15.0,
                    "on_error": "continue",
                },
                {
                    "id": "announce_work",
                    "label": "Announce Ready",
                    "tool": "speak",
                    "args": {"text": "Work mode ready."},
                    "delay_after_sec": 0.0,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
            ],
        },
        "movie_mode": {
            "name": "Movie Mode",
            "aliases": ["movie mode", "cinema mode", "watch a movie"],
            "description": "Pause background media, dim HUD to orb mode, and confirm.",
            "steps": [
                {
                    "id": "pause_bg_media",
                    "label": "Pause Background Media",
                    "tool": "media_pause",
                    "args": {},
                    "delay_after_sec": 0.3,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
                {
                    "id": "dim_hud",
                    "label": "Dim HUD Mode",
                    "tool": "set_hud_mode",
                    "args": {"mode": "orb"},
                    "delay_after_sec": 0.3,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
                {
                    "id": "announce_movie",
                    "label": "Announce Ready",
                    "tool": "speak",
                    "args": {"text": "Movie mode active."},
                    "delay_after_sec": 0.0,
                    "timeout_sec": 10.0,
                    "on_error": "continue",
                },
            ],
        },
    }


def slugify_routine(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    return s or "routine"


def normalize_step(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    tool = str(raw.get("tool") or "").strip()
    label = str(raw.get("label") or tool or f"Step {idx + 1}").strip()
    sid = str(raw.get("id") or f"step_{idx + 1}").strip()
    args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
    try:
        delay = max(0.0, min(60.0, float(raw.get("delay_after_sec", 0.5))))
    except Exception:
        delay = 0.5
    try:
        timeout = max(1.0, min(120.0, float(raw.get("timeout_sec", 20.0))))
    except Exception:
        timeout = 20.0
    on_err = str(raw.get("on_error") or "continue").strip().lower()
    if on_err not in ("stop", "continue"):
        on_err = "continue"
    return {
        "id": sid,
        "label": label,
        "tool": tool,
        "args": dict(args),
        "delay_after_sec": delay,
        "timeout_sec": timeout,
        "on_error": on_err,
    }


def normalize_routine(slug: str, raw: dict[str, Any]) -> dict[str, Any]:
    name = str(raw.get("name") or slug).strip() or slug
    aliases = [str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip()]
    desc = str(raw.get("description") or "").strip()
    raw_steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    steps = [normalize_step(s, i) for i, s in enumerate(raw_steps) if isinstance(s, dict) and str(s.get("tool") or "").strip()]
    return {
        "name": name,
        "aliases": aliases,
        "description": desc,
        "steps": steps,
    }


def normalize_routines_map(raw: Any) -> dict[str, dict[str, Any]]:
    if raw is None:
        return default_starter_routines()
    if not isinstance(raw, dict):
        return default_starter_routines()
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, dict):
            slug = slugify_routine(k)
            out[slug] = normalize_routine(slug, v)
    return out


class RoutineStore:
    def __init__(self, prefs: Optional[UserPrefs] = None):
        self.prefs = prefs or UserPrefs("data/user_prefs.json")
        if not self.prefs.data.get("routines") and "routines" not in self.prefs.data:
            self.prefs.load()

    def list_routines(self) -> dict[str, dict[str, Any]]:
        r = self.prefs.data.get("routines")
        if not isinstance(r, dict):
            r = default_starter_routines()
            self.prefs.update({"routines": r})
        return copy.deepcopy(r)

    def resolve(self, query: str) -> tuple[Optional[str], Optional[dict[str, Any]]]:
        q = (query or "").strip().lower()
        if not q:
            return None, None
        routines = self.list_routines()
        # Strip helper verbs ("run gaming mode" -> "gaming mode")
        q_clean = re.sub(r"^(?:run|start|execute|activate|trigger)\s+(?:the\s+)?", "", q).strip()
        q_clean = re.sub(r"\s+routine$", "", q_clean).strip()

        for cand in (q, q_clean):
            slug_cand = slugify_routine(cand)
            if slug_cand in routines:
                return slug_cand, routines[slug_cand]
            for slug, r in routines.items():
                if r["name"].lower() == cand:
                    return slug, r
                if any(a.lower() == cand for a in r.get("aliases", [])):
                    return slug, r

        # Substring / fuzzy match across names and aliases
        search_pool: list[tuple[str, str]] = []
        for slug, r in routines.items():
            search_pool.append((r["name"].lower(), slug))
            search_pool.append((slug, slug))
            for a in r.get("aliases", []):
                search_pool.append((a.lower(), slug))

        for label, slug in search_pool:
            if q_clean and (q_clean in label or label in q_clean):
                return slug, routines[slug]

        close = difflib.get_close_matches(q_clean, [lbl for lbl, _ in search_pool], n=1, cutoff=0.65)
        if close:
            for lbl, slug in search_pool:
                if lbl == close[0]:
                    return slug, routines[slug]
        return None, None

    def save(
        self,
        name: str,
        steps: list[dict[str, Any]],
        aliases: Optional[list[str]] = None,
        description: str = "",
        registry: Optional[ToolRegistry] = None,
    ) -> dict[str, Any]:
        slug = slugify_routine(name)
        norm = normalize_routine(slug, {
            "name": name.strip() or slug,
            "aliases": aliases or [],
            "description": description,
            "steps": steps,
        })
        if not norm["steps"]:
            return {"ok": False, "error": "Routine must contain at least one valid step."}
        if registry is not None:
            bad = [s["tool"] for s in norm["steps"] if s["tool"] not in BUILTIN_ROUTINE_TOOLS and registry.get(s["tool"]) is None]
            if bad:
                return {"ok": False, "error": f"Unknown tool(s): {', '.join(bad)}", "unknown_tools": bad}
        routines = self.list_routines()
        routines[slug] = norm
        self.prefs.update({"routines": routines})
        return {"ok": True, "slug": slug, "routine": norm}

    def delete(self, name: str) -> dict[str, Any]:
        slug, _ = self.resolve(name)
        if not slug:
            slug = slugify_routine(name)
        routines = self.list_routines()
        if slug not in routines:
            return {"ok": False, "error": f"Routine '{name}' not found."}
        removed = routines.pop(slug)
        self.prefs.update({"routines": routines})
        return {"ok": True, "deleted": slug, "name": removed.get("name", slug)}


def find_destructive_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flagged: list[dict[str, Any]] = []
    for i, st in enumerate(steps):
        tool = str(st.get("tool") or "").strip().lower()
        label = str(st.get("label") or "").strip().lower()
        args_blob = str(st.get("args") or "").lower()
        reasons: list[str] = []
        if tool in DESTRUCTIVE_TOOLS:
            reasons.append(f"tool:{tool}")
        for kw in DESTRUCTIVE_KEYWORDS:
            if re.search(rf"\b{re.escape(kw)}\b", f"{label} {tool} {args_blob}"):
                reasons.append(f"keyword:{kw}")
                break
        if reasons:
            flagged.append({"index": i, "id": st.get("id"), "label": st.get("label"), "tool": tool, "reasons": reasons})
    return flagged


class RoutineRunner:
    """Executes routines sequentially with interruptible delays and live HUD events."""

    def __init__(
        self,
        store: RoutineStore,
        registry: ToolRegistry,
        bus: Optional[EventBus] = None,
        prefs: Optional[UserPrefs] = None,
        tts: Any = None,
    ):
        self.store = store
        self.registry = registry
        self.bus = bus
        self.prefs = prefs or store.prefs
        self.tts = tts
        self._run_lock = threading.Lock()
        self.abort_event = threading.Event()
        self._active_thread: Optional[threading.Thread] = None
        self._state: dict[str, Any] = {
            "run_id": None,
            "routine_name": "",
            "status": "idle",
            "current_index": -1,
            "total_steps": 0,
            "started_at": 0.0,
            "abort_hotkey": "Ctrl+Alt+X",
            "steps": [],
        }

    def is_running(self) -> bool:
        with self._run_lock:
            return self._state.get("status") == "running"

    def get_status(self) -> dict[str, Any]:
        with self._run_lock:
            return copy.deepcopy(self._state)

    def _emit_status(self) -> None:
        snap = self.get_status()
        if not self.bus:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish("routine_status", snap))
        except RuntimeError:
            try:
                asyncio.run(self.bus.publish("routine_status", snap))
            except Exception:
                pass

    def abort(self, reason: str = "manual") -> dict[str, Any]:
        """Immediately signal abort for any active routine run."""
        with self._run_lock:
            if self._state.get("status") != "running":
                return {"ok": False, "aborted": False, "error": "No routine is currently running."}
            self.abort_event.set()
            self._state["status"] = "aborted"
            self._state["abort_reason"] = reason
            for st in self._state["steps"]:
                if st["status"] == "pending":
                    st["status"] = "aborted"
                    st["detail"] = f"Aborted ({reason})"
        if self.tts is not None and hasattr(self.tts, "stop"):
            try:
                self.tts.stop()
            except Exception:
                pass
        self._emit_status()
        if self.bus:
            try:
                asyncio.run(self.bus.publish("routine_aborted", {"reason": reason, "run_id": self._state.get("run_id")}))
            except Exception:
                pass
        return {"ok": True, "aborted": True, "reason": reason, "state": self.get_status()}

    def _execute_builtin_or_tool(self, step: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        tool = step["tool"]
        args = dict(step.get("args") or {})
        if dry_run:
            return {"ok": True, "dry_run": True, "detail": f"Dry-run simulated '{tool}'"}

        if tool == "wait":
            secs = max(0.0, float(args.get("seconds", args.get("sec", 1.0)) or 1.0))
            interrupted = self.abort_event.wait(secs)
            if interrupted:
                return {"aborted": True, "detail": "Wait aborted"}
            return {"ok": True, "detail": f"Waited {secs:.1f}s"}

        if tool == "speak":
            txt = str(args.get("text") or "").strip()
            if self.bus and txt:
                try:
                    asyncio.run(self.bus.publish("assistant_text", {"text": txt, "fast_lane": True}))
                except Exception:
                    pass
            if self.tts is not None and txt and hasattr(self.tts, "speak_text"):
                try:
                    asyncio.run(self.tts.speak_text(txt))
                except Exception:
                    pass
            return {"ok": True, "detail": txt or "Spoken"}

        if tool == "media_pause":
            try:
                from integrations import media_smtc
                if not media_smtc.is_available():
                    return {"skipped": True, "reason": "Windows SMTC not installed"}
                res = media_smtc.media_action("pause")
                if not res.get("ok"):
                    return {"skipped": True, "reason": res.get("error", "No active media session")}
                return {"ok": True, "detail": "Media paused"}
            except Exception as exc:
                return {"skipped": True, "reason": str(exc)[:100]}

        if tool == "set_hud_mode":
            mode = str(args.get("mode") or "orb").lower()
            try:
                self.prefs.update({"default_visual_mode": mode})
            except Exception:
                pass
            if self.bus:
                try:
                    asyncio.run(self.bus.publish("settings_updated", {"default_visual_mode": mode}))
                except Exception:
                    pass
            return {"ok": True, "detail": f"HUD mode set to {mode}"}

        if tool == "check_unread_emails":
            tool_obj = self.registry.get("list_emails")
            if tool_obj is None:
                return {"skipped": True, "reason": "Email tool not registered"}
            res = self.registry.execute("list_emails", {"unread_only": True, "limit": int(args.get("limit", 5) or 5)})
            if isinstance(res, dict) and not res.get("ok") and "not configured" in str(res.get("error", "")).lower():
                return {"skipped": True, "reason": "Email (IMAP) not configured"}
            return res if isinstance(res, dict) else {"ok": True, "result": res}

        # Special graceful skipping for optional Discord VC alias / unopened Discord
        if tool == "discord_join_vc":
            ch = str(args.get("channel_name") or "").strip().lower()
            aliases = self.prefs.data.get("discord_vc_aliases") or {}
            if ch == "squad" and ch not in aliases:
                return {"skipped": True, "reason": "No Discord VC alias configured for 'squad'"}

        reg_tool = self.registry.get(tool)
        if reg_tool is None:
            return {"ok": False, "error": f"Unknown tool: {tool}"}

        res = reg_tool.handler(**args)
        if asyncio.iscoroutine(res):
            res = asyncio.run(res)
        if isinstance(res, dict):
            err_low = str(res.get("error") or "").lower()
            if not res.get("ok", True) and any(k in err_low for k in ("not configured", "not installed", "not open", "not found")):
                # Optional non-critical step gracefully skips if integration isn't active
                if step.get("on_error", "continue") == "continue":
                    return {"skipped": True, "reason": res.get("error")}
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    def start(
        self,
        name: str,
        dry_run: bool = False,
        confirmed: bool = False,
        blocking: bool = False,
    ) -> dict[str, Any]:
        slug, routine = self.store.resolve(name)
        if not routine:
            return {"ok": False, "error": f"Routine '{name}' not found."}

        steps = routine.get("steps") or []
        if not confirmed and not dry_run:
            flagged = find_destructive_steps(steps)
            if flagged:
                return {
                    "ok": False,
                    "needs_confirmation": True,
                    "routine_name": routine["name"],
                    "flagged_steps": flagged,
                    "reason": "Routine contains potentially destructive step(s); confirm to proceed.",
                }

        run_id = str(uuid.uuid4())[:8]
        with self._run_lock:
            if self._state.get("status") == "running":
                return {
                    "ok": False,
                    "error": f"Routine '{self._state.get('routine_name')}' is already running. Abort it first.",
                    "active_run": copy.deepcopy(self._state),
                }
            self.abort_event.clear()
            self._state = {
                "run_id": run_id,
                "slug": slug,
                "routine_name": routine["name"],
                "status": "running",
                "dry_run": bool(dry_run),
                "current_index": 0,
                "total_steps": len(steps),
                "started_at": time.time(),
                "abort_hotkey": "Ctrl+Alt+X",
                "steps": [
                    {
                        "id": s["id"],
                        "label": s["label"],
                        "tool": s["tool"],
                        "status": "pending",
                        "duration_ms": 0.0,
                        "detail": "",
                    }
                    for s in steps
                ],
            }

        self._emit_status()

        def _worker():
            final_status = "completed"
            for idx, step in enumerate(steps):
                if self.abort_event.is_set():
                    final_status = "aborted"
                    with self._run_lock:
                        for j in range(idx, len(steps)):
                            if self._state["steps"][j]["status"] == "pending":
                                self._state["steps"][j]["status"] = "aborted"
                    break

                with self._run_lock:
                    self._state["current_index"] = idx
                    self._state["steps"][idx]["status"] = "running"
                self._emit_status()

                t0 = time.perf_counter()
                try:
                    res = self._execute_builtin_or_tool(step, dry_run=dry_run)
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
                dur = round((time.perf_counter() - t0) * 1000, 1)

                if self.abort_event.is_set() or (isinstance(res, dict) and res.get("aborted")):
                    final_status = "aborted"
                    with self._run_lock:
                        self._state["steps"][idx]["status"] = "aborted"
                        self._state["steps"][idx]["duration_ms"] = dur
                        self._state["steps"][idx]["detail"] = "Aborted"
                        for j in range(idx + 1, len(steps)):
                            self._state["steps"][j]["status"] = "aborted"
                    break

                if isinstance(res, dict) and res.get("skipped"):
                    with self._run_lock:
                        self._state["steps"][idx]["status"] = "skipped"
                        self._state["steps"][idx]["duration_ms"] = dur
                        self._state["steps"][idx]["detail"] = str(res.get("reason") or "Skipped")
                elif isinstance(res, dict) and (res.get("ok") is False or res.get("opened") is False or res.get("error")):
                    err_msg = str(res.get("error") or "Step failed")
                    with self._run_lock:
                        self._state["steps"][idx]["status"] = "failed"
                        self._state["steps"][idx]["duration_ms"] = dur
                        self._state["steps"][idx]["detail"] = err_msg
                    if step.get("on_error", "continue") == "stop":
                        final_status = "failed"
                        self._emit_status()
                        break
                else:
                    detail = str((res or {}).get("detail") or (res or {}).get("matched_name") or "Done") if isinstance(res, dict) else "Done"
                    with self._run_lock:
                        self._state["steps"][idx]["status"] = "done"
                        self._state["steps"][idx]["duration_ms"] = dur
                        self._state["steps"][idx]["detail"] = detail

                self._emit_status()

                delay = float(step.get("delay_after_sec", 0.0) or 0.0)
                if delay > 0 and idx < len(steps) - 1:
                    if self.abort_event.wait(delay):
                        final_status = "aborted"
                        with self._run_lock:
                            for j in range(idx + 1, len(steps)):
                                self._state["steps"][j]["status"] = "aborted"
                        break

            with self._run_lock:
                self._state["status"] = final_status
            self._emit_status()

        if blocking:
            _worker()
            return {"ok": True, "run_id": run_id, "state": self.get_status()}

        t = threading.Thread(target=_worker, daemon=True, name=f"ultron-routine-{run_id}")
        self._active_thread = t
        t.start()
        return {"ok": True, "run_id": run_id, "started": True, "routine_name": routine["name"]}


def register_routine_tools(registry: ToolRegistry, runner: RoutineRunner) -> None:
    registry.register(Tool(
        name="run_routine",
        description="Run a saved multi-step ULTRON routine by name or voice alias (e.g. Gaming Mode, Work Mode, Movie Mode, squad up).",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Routine name or alias."},
                "dry_run": {"type": "boolean", "default": False},
                "confirmed": {"type": "boolean", "default": False},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=lambda name, dry_run=False, confirmed=False: runner.start(name=name, dry_run=dry_run, confirmed=confirmed),
        tier=1,
    ))
    registry.register(Tool(
        name="abort_routine",
        description="Immediately abort the currently running routine.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: runner.abort(reason="tool"),
        tier=1,
    ))
    registry.register(Tool(
        name="list_routines",
        description="List all saved multi-step routines and active routine status.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: {"ok": True, "routines": runner.store.list_routines(), "active": runner.get_status()},
        tier=1,
    ))
    registry.register(Tool(
        name="save_routine",
        description="Create or update a multi-step routine.",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "description": {"type": "string", "default": ""},
            },
            "required": ["name", "steps"],
            "additionalProperties": False,
        },
        handler=lambda name, steps, aliases=None, description="": runner.store.save(
            name=name, steps=steps, aliases=aliases, description=description, registry=registry
        ),
        tier=1,
    ))
    registry.register(Tool(
        name="delete_routine",
        description="Delete a saved routine by name.",
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=lambda name: runner.store.delete(name),
        tier=1,
    ))
