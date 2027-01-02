"""Auto-approval through the real pending, MCP, mission and SQLite services."""

import json
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from unittest.mock import Mock

import pytest
from ace_lab.api.events import EventHub
from ace_lab.bridge.katyusha import BridgeError
from ace_lab.config import Settings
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
    assert policy["max_sims_per_approval"] is None and policy["max_daily_auto_sims"] is None
    assert propose(lab, "manual")["status"] == "pending"
    assert not client.get(url).json()["recent_log"]
    for patch in (
        {"enabled": 1},
        {"rules": {"submit": True}},
        {"rules": {"paid_simulations": "yes"}},
        {"max_sims_per_approval": -1},
        {"max_sims_per_approval": True},
        {"max_daily_auto_sims": 1.5},
        {"max_daily_auto_sims": "1"},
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
    with pytest.raises(ValueError):
        state.auto_approve.update_policy(pid, max_sims_per_approval=-1)
    caps = {"max_sims_per_approval": 601, "max_daily_auto_sims": 6000}
    assert caps.items() <= client.patch(url, json=caps).json()["policy"].items()
    reset = client.patch(url, json={"max_daily_auto_sims": None}).json()["policy"]
    assert reset["max_daily_auto_sims"] is None and reset["max_sims_per_approval"] == 601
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
    state.quant.master_super.stage(sid, {"selections": ["a", "b", "c", "d", "e"]})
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


def test_unlimited_usage_and_mandatory_gates(lab):
    state, pid, _ = lab
    service = state.auto_approve
    service.update_policy(pid, enabled=True)
    ms = state.quant.master_super
    rid = ms.create_run("large", {"send_cap": None, "project_ref": pid})["id"]
    staged = ms.stage(rid, {"selections": [f"s{i}" for i in range(61)],
                            "combos": [f"c{i}" for i in range(100)]})
    start = {"action": "resume", "params": {"run_id": rid, "expected_revision": staged["revision"]}}
    assert propose(lab, "large", "super_proposal", start)["status"] == "approved"
    for i in range(51):
        assert propose(lab, f"routine-{i}")["status"] == "approved"
    usage = service.get_state(pid)["usage_today"]
    assert usage["auto_sims_used"] == len(staged["pair_ids"]) == 6100
    assert usage["auto_approved_count"] == 52
    for reason, actions in (
        ("zero_auto_submit", ["submit", "dispatch_review_batch", "confirm_submit"]),
        ("security_requires_human", ["rotate_credentials", "auth", "security", "permissions", "signout", "forget"]),
        ("scope_change_requires_human", ["change_scope", "expand_scope"]),
        ("external_bridge_requires_human", ["external_cost"]),
        ("destructive_requires_human", ["delete", "clear", "prune", "drop", "reset", "destroy", "wipe"]),
    ):
        for action in actions:
            row = propose(lab, action, payload={**NOTE, "action": action})
            assert row["status"] == "pending" and service.evaluate(pid, row)["reason"] == reason
    service.update_policy(pid, max_daily_auto_sims=0)
    assert propose(lab, "zero", "super_proposal", start)["status"] == "pending"


def test_finite_policy_limits_unlimited_runs(lab):
    state, pid, _ = lab
    service = state.auto_approve
    service.update_policy(pid, enabled=True, max_sims_per_approval=1)
    mr, ms = state.quant.master_regular, state.quant.master_super
    rid = mr.create_run("regular", {"send_cap": None, "project_ref": pid})["id"]
    mr.stage_candidates(rid, {"expressions": ["close", "open"]})
    quote = mr.quote(rid, {"selection": {"candidate_ids": ["one"]}})
    start = {"action": "start", "params": {key: quote[key] for key in ("run_id", "quote_id", "seal")}}
    start["params"]["expected_revision"] = quote["revision"]
    sid = ms.create_run("super", {"preview_cap": None, "project_ref": pid})["id"]
    ms.stage(sid, {"selections": ["own", "other"]})
    preview = {"action": "preview_selections", "params": dict(START, run_id=sid, expected_revision=2)}
    for kind, payload in (("master_proposal", start), ("super_proposal", preview)):
        row = propose(lab, kind, kind, payload)
        assert row["status"] == "pending"
        assert service.evaluate(pid, row)["estimated_sims"] == 2
    state.master_regular.execute_control.assert_not_called()
    state.master_super.execute_control.assert_not_called()


@pytest.mark.parametrize("cap", [0, 3, None])
def test_campaign_scope_and_cumulative_reservations(lab, cap):
    state, pid, _ = lab
    m = state.missions.launch_mission(
        pid, blueprint_id="regular_evolve", auto_start=False, auto_approve_mode="full_research",
        send_cap=cap, max_cycles=None,
    )["mission"]
    tid = m["thread_id"]
    state.repo.update_thread(tid, status="running")
    for key, draft in (
        ("foreign", {"project_ref": "elsewhere"}),
        ("expanded", {"scopes": [{"region": "USA"}, {"region": "EUR"}]}),
        ("settings", {"settings": {"decay": 9}}),
        ("track", {"track": "ATOM"}),
        ("first", {}),
        ("second", {}),
    ):
        run = state.quant.master_regular.create_run(key, {"project_ref": pid, "send_cap": 2, **draft})
        payload = {"action": "start", "params": dict(START, run_id=run["id"])}
        row = propose(lab, key, "master_proposal", payload, tid)
        if draft:
            assert row["status"] == "pending"
            assert state.auto_approve.evaluate(pid, row)["reason"] == "scope_change_requires_human"
        else:
            allowed = cap is None or (cap == 3 and key == "first")
            assert row["status"] == ("approved" if allowed else "pending")
            retry, duplicate = state.pending.propose(pid, "agent", "master_proposal", key, payload, key, tid)
            assert duplicate and retry["id"] == row["id"]
    expected = {0: 0, 3: 1, None: 2}[cap]
    usage = state.auto_approve.get_state(pid)["usage_today"]
    assert usage["auto_sims_used"] == 2 * expected and usage["auto_approved_count"] == expected
    assert state.master_regular.execute_control.call_count == expected


def test_failed_reservation_crossing_midnight(lab, monkeypatch):
    state, pid, _ = lab
    state.auto_approve.update_policy(pid, enabled=True)
    monkeypatch.setattr(auto_approve, "utc_now", lambda: "2026-01-01T23:59:59.000Z")
    start = {"action": "start", "params": START}
    propose(lab, "paid", "master_proposal", start)

    def fail(*args, **kwargs):
        monkeypatch.setattr(auto_approve, "utc_now", lambda: "2026-01-02T00:00:00.000Z")
        raise BridgeError("WAITING_AUTH", "Session expired")

    state.master_regular.execute_control.side_effect = fail
    assert propose(lab, "retry", "master_proposal", start)["status"] == "pending"
    old = state.repo.kv_get(f"auto_approve.usage.{pid}.2026-01-01")
    today = state.auto_approve.get_state(pid)["usage_today"]
    assert old["auto_approved_count"] == old["auto_sims_used"] == 1
    assert today["auto_approved_count"] == today["auto_sims_used"] == 0


@pytest.mark.parametrize("env", [None, "false", "0", "true", "1"])
def test_bot_override_and_write_ceiling(lab, client, monkeypatch, env):
    state, pid, url = lab
    if env is None:
        monkeypatch.delenv("ACE_LAB_BOT_SUBMIT_ENABLED", raising=False)
    else:
        monkeypatch.setenv("ACE_LAB_BOT_SUBMIT_ENABLED", env)
    monkeypatch.setattr(state.workspace, "settings", Settings.from_env())
    default = client.get(url).json()
    assert not default["policy"]["allow_bot_submit"] and default["daily_submit_cap"] == 4
    assert not default["bot_submit_effective_enabled"]
    enabled = env in {"true", "1"}
    locked = env in {"false", "0"}
    assert default["bot_submit_env_override"] is (None if env is None else enabled)
    assert default["bot_submit_global_locked"] is locked
    assert default["bot_submit_global_enabled"] is enabled
    assert client.patch(url, json={"enabled": True}).json()["bot_submit_effective_enabled"] is enabled
    tid = state.repo.create_thread(pid, "mock-acp", "Writable")["id"]
    readonly = state.repo.create_thread(pid, "mock-acp", "Review", access="read")["id"]
    payload = {"action": "dispatch_review_batch", "params": DISPATCH}
    assert client.patch(url, json={"allow_bot_submit": True}).json()["bot_submit_effective_enabled"] is not locked
    with pytest.raises(PermissionError, match="access_denied"):
        propose(lab, "readonly", "submission_proposal", payload, readonly)
    assert propose(lab, "unscoped", "submission_proposal", payload)["status"] == "pending"
    row = propose(lab, "writable", "submission_proposal", payload, tid)
    assert row["status"] == ("pending" if locked else "approved")
    assert state.submission_hub.dispatch_review_batch.call_count == int(not locked)
    if locked:
        assert client.get(url).json()["recent_log"][0]["reason"] == "bot_submit_global_locked"


def test_bot_settings_are_operator_only(lab, client, monkeypatch, tmp_path):
    state, pid, url = lab
    monkeypatch.setenv("ACE_LAB_BOT_SUBMIT_ENABLED", "yes")
    with pytest.raises(ValueError, match="ACE_LAB_BOT_SUBMIT_ENABLED"):
        Settings.from_env()
    monkeypatch.delenv("ACE_LAB_BOT_SUBMIT_ENABLED")
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(tmp_path))
    (tmp_path / "lab.toml").write_text("bot_submit_enabled = true")
    assert Settings.from_env().bot_submit_enabled
    for cap in (False, True, -1, 1.5, "4"):
        assert client.patch(url, json={"daily_submit_cap": cap}).status_code == 422
    assert client.patch(url, json={"rules": {"allow_bot_submit": True}}).status_code == 422
    assert client.patch(url, json={"allow_bot_submit": 1}).status_code == 422
    for preset in ("full_research", "zero_spend", "custom"):
        state.auto_approve.update_policy(pid, enabled=True, preset=preset)
        assert not state.auto_approve.get_state(pid)["bot_submit_effective_enabled"]
    for selector in ("#submit", "#confirm", "#%63onfirm"):
        assert state.permissions.evaluator("ace_lab_webview_act", "execute", {
            "action": "click", "selector": selector,
        }) == ("deny", "zero_auto_submit")
    assert all("allow_bot_submit" not in json.dumps(t["inputSchema"]) for t in list_tool_descriptors())
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    result = dispatch_tool(
        "ace_lab_hub_propose_dispatch",
        dict(DISPATCH, title="Review", idempotency_key="operator", allow_bot_submit=True),
        state=state, project_id=pid, thread_id=tid,
    )
    assert result["isError"] and not state.auto_approve.get_state(pid)["policy"]["allow_bot_submit"]
