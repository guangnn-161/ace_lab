"""Auto-approval through the real pending, MCP, mission and SQLite services."""

import json
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from unittest.mock import Mock

import pytest
from ace_lab.api.events import EventHub
from ace_lab.bridge.katyusha import BridgeError
from ace_lab.governance import auto_approve
from ace_lab.governance.auto_approve import AutoApproveService, classify
from ace_lab.mcp_server.server import dispatch_tool, list_tool_descriptors

START = {"run_id": "run1", "expected_revision": 1, "quote_id": "q1", "seal": "a" * 64}
DISPATCH = {
    "batch_id": "b1",
    "batch_hash": "a" * 64,
    "pool_hash": "b" * 64,
    "alpha_ids": ["a1"],
    "track": "REGULAR",
}
NOTE = {"slug": "research", "body": "Findings"}


@pytest.fixture
def lab(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("Approval")["id"]
    for bridge, method in (
        (state.master_regular, "execute_control"),
        (state.master_super, "execute_control"),
        (state.submission_hub, "classify_and_stage"),
        (state.submission_hub, "create_review_preview"),
        (state.submission_hub, "dispatch_review_batch"),
    ):
        monkeypatch.setattr(bridge, method, Mock(return_value={"ok": True}))
    monkeypatch.setattr(state.quant.brain, "verified_identity", lambda: None)
    monkeypatch.setattr(state.supervisor, "send_message", Mock())
    return state, pid, f"/api/v1/projects/{pid}/auto-approve"


def propose(lab, key, kind="note", payload=NOTE, tid=None):
    state, pid, _ = lab
    row, duplicate = state.pending.propose(pid, "agent", kind, key, payload, key, tid)
    assert not duplicate
    return row


def test_policy_defaults_validation_and_events(lab, client, monkeypatch):
    state, pid, url = lab
    events = Mock()
    monkeypatch.setattr(state.events, "publish_sync", events)
    default = client.get(url).json()
    assert default["hard_blocked"] == ["submission_proposal:dispatch_review_batch"]
    policy = default["policy"]
    assert not policy["enabled"] and not policy["kill_switch"]
    assert policy["preset"] == "full_research" and all(policy["rules"].values())
    assert policy["max_sims_per_approval"] == 30 and policy["max_daily_auto_sims"] == 120
    assert propose(lab, "manual")["status"] == "pending"
    assert not client.get(url).json()["recent_log"]
    for patch in (
        {"enabled": 1},
        {"rules": {"submit": True}},
        {"rules": {"paid_simulations": "yes"}},
        {"max_sims_per_approval": 501},
        {"max_daily_auto_sims": -1},
        {"preset": "unsafe"},
    ):
        assert client.patch(url, json=patch).status_code == 422
    custom = client.patch(url, json={"rules": {"local_writes": False}}).json()["policy"]
    assert custom["preset"] == "custom" and not custom["rules"]["local_writes"]
    changed = client.patch(
        url,
        json={
            "enabled": True,
            "rules": {"local_writes": True, "paid_simulations": False},
        },
    ).json()["policy"]
    assert changed["preset"] == "zero_spend"
    events.assert_called_with(
        "auto_approve.updated",
        {
            "project_id": pid,
            "enabled": True,
            "kill_switch": False,
        },
        project_id=pid,
    )
    clamped = state.auto_approve.update_policy(
        pid,
        max_daily_auto_sims=6000,
        max_sims_per_approval=-1,
    )["policy"]
    assert clamped["max_daily_auto_sims"] == 5000 and clamped["max_sims_per_approval"] == 0
    assert client.get(url.replace(pid, "missing")).status_code == 404


@pytest.mark.parametrize("preset", ["full_research", "zero_spend"])
def test_mcp_approval_receipts_and_undo(lab, client, preset):
    state, pid, url = lab
    assert len(list_tool_descriptors()) == 85
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    client.patch(url, json={"enabled": True, "preset": preset}).raise_for_status()
    for tool, args in (
        ("propose_note", NOTE),
        ("propose_memory", {"lesson": "Check scope", "rationale": "Avoid drift"}),
        ("propose_bridge_action", {"action": "stage_draft", "params": {}, "region": "USA"}),
        ("master_propose_reconcile", {"run_id": "r1", "expected_revision": 1, "receipt_id": "x1"}),
        ("hub_propose_stage", {"alpha_id": "a1", "track": "REGULAR", "region": "USA"}),
        ("hub_propose_review", {"region": "USA", "selected_alpha_ids": ["a1"]}),
        ("master_propose_start", START),
        ("super_propose_start", START),
    ):
        params = dict(args, title="Research", idempotency_key=tool)
        result = dispatch_tool(
            "ace_lab_" + tool,
            params,
            state=state,
            project_id=pid,
            thread_id=tid,
        )
        assert "pending_write_id" in result, result
        key = result["pending_write_id"]
        if preset == "zero_spend" and tool.endswith("_start"):
            assert result["status"] == "pending" and "auto_approved" not in result
            log = client.get(url).json()["recent_log"][0]
            assert log["reason"] == "category_disabled:paid_simulations"
            continue
        assert result["auto_approved"] is True and result["status"] == "approved"
        assert state.repo.get_write_undo(key)
        if tool not in ("propose_note", "propose_memory"):
            assert result["receipt"]["pending_id"] == key
        retry = dispatch_tool(
            "ace_lab_" + tool,
            params,
            state=state,
            project_id=pid,
            thread_id=tid,
        )
        assert retry == {"pending_write_id": key, "deduplicated": True, "status": "approved"}
    usage = client.get(url).json()["usage_today"]
    paid = 2 if preset == "full_research" else 0
    assert usage["auto_approved_count"] == 6 + paid and usage["auto_sims_used"] == paid


def test_immutable_human_gates_and_sweep(lab, client):
    state, pid, url = lab
    mission = state.missions.launch_mission(
        pid,
        blueprint_id="submission_prep",
        auto_start=False,
        auto_approve_mode="full_research",
    )["mission"]
    final = {"action": "dispatch_review_batch", "params": DISPATCH}
    manual = propose(lab, "manual", "submission_proposal", final)
    assert client.get(url).json()["recent_log"][0]["reason"] == "zero_auto_submit"
    state.auto_approve.update_policy(pid, enabled=True, preset="full_research")
    row = propose(lab, "final", "submission_proposal", final, mission["thread_id"])
    external = propose(
        lab,
        "external",
        "bridge_proposal",
        {
            "action": "katyusha_queue_enqueue",
            "region": "USA",
            "params": {"alpha_id": "a", "check_kind": "PRODUCTION", "source_ref": "r"},
        },
    )
    result = client.post(url + "/sweep").json()
    assert result["denied"] == [manual["id"], row["id"], external["id"]]
    assert not result["approved"] and not result["errors"]
    assert [e["reason"] for e in result["state"]["recent_log"][:3]] == [
        "external_bridge_requires_human",
        "zero_auto_submit",
        "zero_auto_submit",
    ]
    for preset in ("zero_spend", "custom", "full_research"):
        state.auto_approve.update_policy(pid, preset=preset)
        assert state.auto_approve.evaluate(pid, row)["reason"] == "zero_auto_submit"
    state.auto_approve.set_kill_switch(pid, True, state.missions)
    assert state.auto_approve.evaluate(pid, row)["reason"] == "zero_auto_submit"
    assert len(state.repo.list_pending_writes(pid, "pending")) == 3
    state.submission_hub.dispatch_review_batch.assert_not_called()
    assert classify("master_proposal", {"action": []}) == ("unknown", None, "unknown_proposal_type")
    malformed = state.auto_approve.evaluate(pid, {**row, "payload_json": "{"})
    assert malformed["decision"] == "denied" and malformed["reason"] == "unknown_proposal_type"


def test_real_quant_estimates_and_caps(lab):
    state, pid, _ = lab
    service = state.auto_approve
    regular = state.quant.master_regular
    rid = regular.create_run("new", {"send_cap": 9})["id"]
    quote = regular.quote(rid, {"expected_revision": 1, "selection": {"candidate_ids": ["a", "b"]}})
    sid = state.quant.master_super.create_run("super", {"send_cap": 8, "preview_cap": 5})["id"]
    with state.quant.db.connect() as db:
        db.execute("UPDATE mr_runs SET send_used=3 WHERE id=?", (rid,))
        db.execute("UPDATE ms_runs SET send_used=2, preview_used=1 WHERE id=?", (sid,))
    start = {"action": "start", "params": dict(START, run_id=rid)}
    quoted = {"action": "start", "params": dict(START, run_id=rid, quote_id=quote["quote_id"])}
    assert service.estimate_sims("master_proposal", start) == 6
    assert service.estimate_sims("master_proposal", quoted) == 2
    assert (
        service.estimate_sims("super_proposal", {"action": "resume", "params": {"run_id": sid}})
        == 6
    )
    preview = {"action": "preview_selections", "params": {"run_id": sid}}
    assert service.estimate_sims("super_proposal", preview) == 4
    service.update_policy(pid, enabled=True, max_sims_per_approval=3, max_daily_auto_sims=3)
    assert propose(lab, "large", "master_proposal", start)["status"] == "pending"
    assert propose(lab, "small", "master_proposal", quoted)["status"] == "approved"
    assert propose(lab, "more", "master_proposal", quoted)["status"] == "pending"
    current = service.get_state(pid)
    assert current["usage_today"]["auto_sims_used"] == 2
    assert [(e["reason"], e["estimated_sims"]) for e in current["recent_log"]] == [
        ("exceeds_daily_sim_cap", 2),
        ("policy_matched", 2),
        ("exceeds_per_approval_sim_cap", 6),
    ]
    with state.quant.db.connect() as db:
        db.execute("UPDATE mr_runs SET send_used=8 WHERE id=?", (rid,))
    assert service.estimate_sims("master_proposal", quoted) == 1


def test_failure_isolation_and_retry(lab, client):
    state, pid, url = lab
    state.auto_approve.update_policy(pid, enabled=True)
    state.master_regular.execute_control.side_effect = BridgeError(
        "WAITING_AUTH", "private details"
    )
    row = propose(lab, "pay", "master_proposal", {"action": "start", "params": START})
    assert row["status"] == "pending"
    result = client.post(url + "/sweep").json()
    assert result["errors"] == [row["id"]] and "private details" not in json.dumps(result)
    usage = result["state"]["usage_today"]
    assert usage["auto_sims_used"] == usage["auto_approved_count"] == 0
    assert usage["by_category"] == {}
    for entry in result["state"]["recent_log"]:
        assert entry["decision"] == "error" and entry["reason"] == "WAITING_AUTH"
    state.master_regular.execute_control.side_effect = None
    assert client.post(url + "/sweep").json()["approved"] == [row["id"]]
    assert state.auto_approve.maybe_approve(state.pending, row)["decision"] == "skipped"
    assert state.auto_approve.get_state(pid)["usage_today"]["auto_sims_used"] == 1


def test_mission_modes_running_thread_and_kill_switch(lab, client):
    state, pid, url = lab
    base = f"/api/v1/projects/{pid}/missions"
    launch = {
        "blueprint_id": "regular_evolve",
        "auto_start": False,
        "auto_approve_mode": "full_research",
    }
    mission = client.post(base, json=launch).json()["mission"]
    tid = mission["thread_id"]
    state.repo.update_thread(tid, status="running")
    assert propose(lab, "during", tid=tid)["status"] == "approved"
    (current,) = state.missions.list_missions(pid)
    assert current["orchestrator_log"][-1]["event"] == "auto_approved_in_turn"
    assert current["cycle"] == 1
    state.supervisor.send_message.assert_not_called()
    settings = base + f"/{mission['id']}/orchestration"
    assert client.patch(settings, json={"auto_approve_mode": "invalid"}).status_code == 422
    state.auto_approve.update_policy(pid, enabled=True)
    client.patch(settings, json={"auto_approve_mode": "off"}).raise_for_status()
    assert propose(lab, "off", tid=tid)["status"] == "pending"
    assert client.get(url).json()["recent_log"][0]["reason"] == "mission_manual_only"
    client.patch(settings, json={"auto_approve_mode": "zero_spend"}).raise_for_status()
    start = {"action": "start", "params": START}
    assert propose(lab, "zero", "master_proposal", start, tid)["status"] == "pending"
    client.patch(settings, json={"auto_approve_mode": "full_research"}).raise_for_status()
    client.post(base, json=launch).raise_for_status()
    killed = client.post(url + "/kill-switch", json={"active": True}).json()
    assert killed["policy"]["kill_switch"] and not killed["policy"]["enabled"]
    assert killed["recent_log"][0]["reason"] == "kill_switch_activated"
    for item in state.missions.list_missions(pid):
        assert item["paused"] and item["orchestrator_log"][-1]["event"] == "kill_switch_paused"
    for key, thread in (("project", None), ("mission", tid)):
        assert propose(lab, key, tid=thread)["status"] == "pending"
        assert client.get(url).json()["recent_log"][0]["reason"] == "kill_switch_active"
    conflict = client.patch(url, json={"enabled": True})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "kill_switch_active"
    released = client.post(url + "/kill-switch", json={"active": False}).json()
    assert released["recent_log"][0]["reason"] == "kill_switch_released"
    assert not released["policy"]["enabled"] and not released["policy"]["kill_switch"]
    assert client.patch(url, json={"enabled": True}).json()["policy"]["enabled"]


def test_sweep_resumes_idle_mission_and_skips_over_cap(lab, client):
    state, pid, url = lab
    turns = Queue()
    state.supervisor.send_message.side_effect = lambda tid, prompt: turns.put(tid)
    m = state.missions.launch_mission(pid, blueprint_id="regular_evolve", auto_start=False)[
        "mission"
    ]
    note = propose(lab, "one", tid=m["thread_id"])
    second = propose(lab, "two", "memory", {"lesson": "Check"})
    paid = propose(lab, "paid", "master_proposal", {"action": "start", "params": START})
    final = propose(
        lab, "final", "submission_proposal", {"action": "dispatch_review_batch", "params": DISPATCH}
    )
    state.auto_approve.update_policy(pid, enabled=True, max_sims_per_approval=0)
    result = client.post(url + "/sweep").json()
    assert result["approved"] == [note["id"], second["id"]]
    assert result["skipped"] == [paid["id"]] and result["denied"] == [final["id"]]
    assert turns.get(timeout=3) == m["thread_id"]
    assert state.missions.list_missions(pid)[0]["cycle"] == 2


def test_daily_reservation_across_workers(lab):
    state, pid, _ = lab
    rows = [
        propose(lab, key, "master_proposal", {"action": "start", "params": START})
        for key in ("one", "two")
    ]
    state.auto_approve.update_policy(pid, enabled=True, max_daily_auto_sims=1)
    barrier = Barrier(2)

    def approve(row):
        worker = AutoApproveService(state.repo, state.workspace, state.events)
        barrier.wait(timeout=5)
        return worker.maybe_approve(state.pending, row)["reason"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, rows)) == ["exceeds_daily_sim_cap", "policy_matched"]
    assert state.auto_approve.get_state(pid)["usage_today"]["auto_sims_used"] == 1
    state.master_regular.execute_control.assert_called_once()


def test_mission_cap_and_fallback_estimates(lab):
    state, pid, _ = lab
    service = AutoApproveService(state.repo, state.workspace, state.events)
    mission = state.missions.launch_mission(
        pid,
        blueprint_id="regular_evolve",
        auto_start=False,
        auto_approve_mode="full_research",
        send_cap=4,
    )["mission"]
    params = {"estimated_sims": 5, "send_cap": 6}
    payload = {"action": "resume", "params": params}
    row = {
        "kind": "master_proposal",
        "payload_json": json.dumps(payload),
        "thread_id": mission["thread_id"],
    }
    decision = service.evaluate(pid, row)
    assert decision["reason"] == "exceeds_per_approval_sim_cap"
    assert decision["estimated_sims"] == 5 and decision["mission_id"] == mission["id"]
    params["estimated_sims"] = 0
    assert service.estimate_sims("master_proposal", payload, mission) == 6
    params.clear()
    assert service.estimate_sims("master_proposal", payload, mission) == 4
    assert service.estimate_sims("master_proposal", payload) == 1
    assert service.estimate_sims("master_proposal", {"action": "verify"}, mission) == 0


def test_audit_rollover_and_stdio_relay(lab, monkeypatch):
    state, pid, _ = lab
    relay = EventHub(state.repo)
    monkeypatch.setattr(state.auto_approve, "events", relay)
    monkeypatch.setattr(state.pending, "events", relay)
    monkeypatch.setattr(auto_approve, "utc_now", lambda: "2026-01-01T23:59:59.000Z")
    state.auto_approve.update_policy(pid, enabled=True, max_daily_auto_sims=1)
    key = f"auto_approve.log.{pid}"
    state.repo.kv_set(key, [{"pending_id": str(n)} for n in range(100)])
    start = {"action": "start", "params": START}
    row = propose(lab, "day1", "master_proposal", start)
    entries = state.repo.kv_get(key)
    assert len(entries) == 100 and entries[-1]["pending_id"] == "98"
    assert entries[0]["pending_id"] == row["id"]
    events = [item["event"] for item in state.repo.kv_list_prefix("event.relay.").values()]
    assert events.count("auto_approve.updated") == 2
    assert "pending.created" in events and "pending.resolved" in events
    monkeypatch.setattr(auto_approve, "utc_now", lambda: "2026-01-02T00:00:01.000Z")
    assert state.auto_approve.get_state(pid)["usage_today"]["auto_sims_used"] == 0
    assert propose(lab, "day2", "master_proposal", start)["status"] == "approved"
    assert state.repo.kv_get(f"auto_approve.usage.{pid}.2026-01-01")["auto_sims_used"] == 1
