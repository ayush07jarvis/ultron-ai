"""Comprehensive tests for Milestone 18: Multi-Step Routines, Abort Hotkey, HUD API."""
from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from core.abort_hotkey import GlobalAbortHotkey
from core.event_bus import EventBus
from core.routines import RoutineRunner, RoutineStore, register_routine_tools
from core.user_prefs import UserPrefs
from tools.registry import Tool, ToolRegistry
from ui.server import app, runtime


def _make_runner(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    store = RoutineStore(prefs)
    reg = ToolRegistry()
    bus = EventBus()
    runner = RoutineRunner(store=store, registry=reg, bus=bus, prefs=prefs)
    register_routine_tools(reg, runner)
    return prefs, store, reg, bus, runner


def test_starter_routines_seeded_and_fuzzy_alias(tmp_path):
    _, store, _, _, _ = _make_runner(tmp_path)
    routines = store.list_routines()
    assert "gaming_mode" in routines
    assert "work_mode" in routines
    assert "movie_mode" in routines

    slug, rt = store.resolve("squad up")
    assert slug == "gaming_mode"
    assert rt["name"] == "Gaming Mode"


def test_sequential_execution_and_state_transitions(tmp_path):
    _, store, reg, _, runner = _make_runner(tmp_path)
    calls = []
    reg.register(Tool(name="t_one", description="one", parameters={"type": "object", "properties": {}}, handler=lambda: calls.append("one") or {"ok": True}))
    reg.register(Tool(name="t_two", description="two", parameters={"type": "object", "properties": {}}, handler=lambda: calls.append("two") or {"ok": True}))

    store.save("Custom Seq", steps=[
        {"id": "s1", "label": "First", "tool": "t_one", "args": {}, "delay_after_sec": 0.0},
        {"id": "s2", "label": "Second", "tool": "t_two", "args": {}, "delay_after_sec": 0.0},
    ], registry=reg)

    res = runner.start("Custom Seq", blocking=True)
    assert res["ok"] is True
    assert calls == ["one", "two"]
    st = res["state"]
    assert st["status"] == "completed"
    assert [s["status"] for s in st["steps"]] == ["done", "done"]


def test_mid_routine_abort_via_hotkey_interrupts_delay_immediately(tmp_path):
    _, store, reg, _, runner = _make_runner(tmp_path)
    executed = []
    started_s1 = threading.Event()

    def step1():
        executed.append("s1")
        started_s1.set()
        return {"ok": True}

    def step2():
        executed.append("s2")
        return {"ok": True}

    reg.register(Tool(name="s1_tool", description="s1", parameters={"type": "object", "properties": {}}, handler=step1))
    reg.register(Tool(name="s2_tool", description="s2", parameters={"type": "object", "properties": {}}, handler=step2))

    store.save("Long Wait", steps=[
        {"id": "s1", "label": "Step 1", "tool": "s1_tool", "args": {}, "delay_after_sec": 10.0},
        {"id": "s2", "label": "Step 2", "tool": "s2_tool", "args": {}, "delay_after_sec": 0.0},
    ], registry=reg)

    fake_tts = MagicMock()
    hk = GlobalAbortHotkey(routine_runner=runner, tts=fake_tts)

    t0 = time.perf_counter()
    start_res = runner.start("Long Wait", blocking=False)
    assert start_res["ok"] is True
    assert started_s1.wait(timeout=2.0)
    time.sleep(0.05)

    # Simulate Ctrl+Alt+X press
    hk._on_trigger()
    runner._active_thread.join(timeout=2.0)
    elapsed = time.perf_counter() - t0

    assert elapsed < 2.0, f"Abort did not interrupt 10s delay immediately ({elapsed:.2f}s)"
    assert executed == ["s1"]  # step 2 never ran
    st = runner.get_status()
    assert st["status"] == "aborted"
    assert st["steps"][1]["status"] == "aborted"
    fake_tts.stop.assert_called()


def test_on_error_continue_vs_stop(tmp_path):
    _, store, reg, _, runner = _make_runner(tmp_path)
    ran = []
    reg.register(Tool(name="fail_tool", description="fail", parameters={"type": "object", "properties": {}}, handler=lambda: {"ok": False, "error": "boom"}))
    reg.register(Tool(name="ok_tool", description="ok", parameters={"type": "object", "properties": {}}, handler=lambda: ran.append("ok") or {"ok": True}))

    # on_error=continue reaches ok_tool
    store.save("Continue Mode", steps=[
        {"id": "f", "label": "Fail", "tool": "fail_tool", "args": {}, "delay_after_sec": 0.0, "on_error": "continue"},
        {"id": "o", "label": "OK", "tool": "ok_tool", "args": {}, "delay_after_sec": 0.0, "on_error": "continue"},
    ], registry=reg)
    r1 = runner.start("Continue Mode", blocking=True)
    assert r1["state"]["status"] == "completed"
    assert r1["state"]["steps"][0]["status"] == "failed"
    assert r1["state"]["steps"][1]["status"] == "done"
    assert ran == ["ok"]

    # on_error=stop halts before ok_tool
    ran.clear()
    store.save("Stop Mode", steps=[
        {"id": "f", "label": "Fail", "tool": "fail_tool", "args": {}, "delay_after_sec": 0.0, "on_error": "stop"},
        {"id": "o", "label": "OK", "tool": "ok_tool", "args": {}, "delay_after_sec": 0.0, "on_error": "continue"},
    ], registry=reg)
    r2 = runner.start("Stop Mode", blocking=True)
    assert r2["state"]["status"] == "failed"
    assert ran == []


def test_unconfigured_optional_integration_skips_gracefully(tmp_path):
    _, store, reg, _, runner = _make_runner(tmp_path)
    reg.register(Tool(
        name="list_emails",
        description="email",
        parameters={"type": "object", "properties": {"unread_only": {"type": "boolean"}, "limit": {"type": "integer"}}},
        handler=lambda unread_only=True, limit=5: {"ok": False, "error": "IMAP not configured"},
    ))
    store.save("Email Check", steps=[
        {"id": "e", "label": "Emails", "tool": "check_unread_emails", "args": {"limit": 3}, "delay_after_sec": 0.0},
    ])
    res = runner.start("Email Check", blocking=True)
    assert res["state"]["status"] == "completed"
    assert res["state"]["steps"][0]["status"] == "skipped"


def test_preflight_destructive_step_confirmation_guard(tmp_path):
    _, store, reg, _, runner = _make_runner(tmp_path)
    reg.register(Tool(name="close_process", description="close", parameters={"type": "object", "properties": {"name": {"type": "string"}}}, handler=lambda name="": {"ok": True}))
    store.save("Cleanup", steps=[
        {"id": "c", "label": "Terminate app", "tool": "close_process", "args": {"name": "notepad"}, "delay_after_sec": 0.0},
    ], registry=reg)
    blocked = runner.start("Cleanup", blocking=True, confirmed=False)
    assert blocked["ok"] is False
    assert blocked["needs_confirmation"] is True
    assert len(blocked["flagged_steps"]) == 1

    allowed = runner.start("Cleanup", blocking=True, confirmed=True)
    assert allowed["ok"] is True
    assert allowed["state"]["status"] == "completed"


def test_routines_api_endpoints_and_dry_run(tmp_path, monkeypatch):
    prefs = UserPrefs(tmp_path / "api_prefs.json")
    prefs.load()
    store = RoutineStore(prefs)
    runner = RoutineRunner(store=store, registry=runtime.registry, bus=runtime.bus, prefs=prefs)
    monkeypatch.setattr(runtime, "routine_store", store)
    monkeypatch.setattr(runtime, "routine_runner", runner)

    with TestClient(app) as client:
        r_list = client.get("/api/routines")
        assert r_list.status_code == 200
        assert "gaming_mode" in r_list.json()["routines"]

        r_save = client.post("/api/routines", json={
            "name": "Quick Test",
            "aliases": ["quick test"],
            "steps": [{"id": "w", "label": "Wait", "tool": "wait", "args": {"seconds": 0.01}, "delay_after_sec": 0.0}],
        })
        assert r_save.status_code == 200
        assert r_save.json()["slug"] == "quick_test"

        r_run = client.post("/api/routines/quick_test/run", json={"dry_run": True})
        assert r_run.status_code == 200
        assert r_run.json()["started"] is True

        time.sleep(0.1)
        r_st = client.get("/api/routines/status")
        assert r_st.status_code == 200

        r_abort = client.post("/api/routines/abort")
        assert r_abort.status_code == 200

        r_del = client.delete("/api/routines/quick_test")
        assert r_del.status_code == 200
