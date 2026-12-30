"""Integration tests for Master Regular bridge, proxy stripping, pending executor, and safety."""

import hashlib
import hmac
import json
from dataclasses import replace

import httpx
import pytest
from ace_lab.bridge.master_regular import MasterRegularBridge, validate_master_proposal
from ace_lab.mcp_server.server import dispatch_tool


def test_proxy_strips_attestation_and_validates_project(client):
    state = client.app.state
    pid = state.workspace.create_project("Master")["id"]
    seen = {}

    def handle(req):
        seen["headers"] = dict(req.headers)
        seen["path"] = req.url.path
        return httpx.Response(200, json={"items": []})

    state.studio_proxy_transport = httpx.MockTransport(handle)
    bad = client.get(
        "/api/studio/master-regular/runs", headers={"X-Ace-Lab-Project-Id": "missing-proj"}
    )
    assert bad.status_code == 404
    ok = client.get(
        "/api/studio/master-regular/runs",
        headers={
            "X-Ace-Lab-Project-Id": pid,
            "X-ACE-Attestation": "spoof",
            "X-ACE-Signature": "deadbeef",
            "X-Master-Override": "1",
            "X-Bridge-Fake": "1",
        },
    )
    assert ok.status_code == 200
    assert seen["path"] == "/api/master-regular/runs"
    for key in (
        "x-ace-attestation",
        "x-ace-signature",
        "x-master-override",
        "x-bridge-fake",
        "x-ace-lab-project-id",
    ):
        assert key not in seen["headers"]


def test_bridge_attestation_redaction_and_zero_auto_submit(settings):
    secret = "master-hmac-secret-99"
    cfg = replace(settings, master_bridge_secret=secret, katyusha_token="kt-priv-88")
    captured = {}

    def handle(req):
        captured["headers"] = dict(req.headers)
        captured["body"] = req.content.decode("utf-8") if req.content else ""
        return httpx.Response(200, json={"ok": True, "echo": "kt-priv-88"})

    bridge = MasterRegularBridge(cfg, transport=httpx.MockTransport(handle))
    out = bridge.strategies(project_id="proj_1", actor="agent:lead")
    assert "kt-priv-88" not in json.dumps(out)
    raw = captured["headers"]["x-ace-attestation"]
    sig = captured["headers"]["x-ace-signature"]
    expected_sig = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    assert sig == expected_sig
    claims = json.loads(raw)
    assert claims["project"] == "proj_1" and claims["actor"] == "agent:lead"
    assert claims["path"] == "/api/master-regular/strategies"

    with pytest.raises(Exception, match="Private credentials"):
        bridge.stage_candidates(
            "run_1",
            request_id="req_1",
            expected_revision=0,
            expressions=["rank(kt-priv-88)"],
            scope_ids=["sc_1"],
        )

    for bad_action in ("submit", "confirm", "arbitrary_op"):
        with pytest.raises(ValueError):
            validate_master_proposal(bad_action, {"run_id": "run_1", "expected_revision": 0})
    with pytest.raises(ValueError, match="zero_auto_submit"):
        validate_master_proposal(
            "switch_strategy",
            {
                "run_id": "run_1",
                "expected_revision": 0,
                "strategy_id": "evolution",
                "params": {},
                "seed": 1,
                "term_ids": [],
                "reason": "please submit this alpha",
            },
        )


def test_master_proposal_human_approval_and_undo(client, monkeypatch, tmp_path):
    state = client.app.state
    pid = state.workspace.create_project("Approvals")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    critic = state.repo.create_thread(pid, "mock-acp", "Critic", persona_id="critic")["id"]
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", critic)
    assert (
        dispatch_tool(
            "ace_lab_master_propose_pause",
            {"run_id": "run_1", "expected_revision": 2, "title": "Pause", "idempotency_key": "k0"},
            state=state,
        )["error"]["code"]
        == "access_denied"
    )
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    calls = []

    def handle(req):
        calls.append((req.method, req.url.path, json.loads(req.content)))
        return httpx.Response(
            200,
            json={"run_id": "run_1", "revision": 3, "state": "PAUSED", "request_id": "ok"},
        )

    state.master_regular.transport = httpx.MockTransport(handle)
    queued = dispatch_tool(
        "ace_lab_master_propose_start",
        {
            "run_id": "run_1",
            "expected_revision": 2,
            "title": "Start Round 1",
            "idempotency_key": "k1",
            "quote_id": "q_1",
            "seal": "a" * 64,
        },
        state=state,
    )
    assert not queued.get("isError") and not calls
    pending_id = queued["pending_write_id"]
    dup = dispatch_tool(
        "ace_lab_master_propose_start",
        {
            "run_id": "run_1",
            "expected_revision": 2,
            "title": "Start Round 1",
            "idempotency_key": "k1",
            "quote_id": "q_1",
            "seal": "a" * 64,
        },
        state=state,
    )
    assert dup["deduplicated"] and dup["pending_write_id"] == pending_id
    approved = client.post(f"/api/v1/pending-writes/{pending_id}/approve")
    assert approved.status_code == 200, approved.text
    assert len(calls) == 1
    method, path, body = calls[0]
    assert method == "POST" and path == "/api/master-regular/runs/run_1/start"
    assert body["request_id"] == f"pw_{pending_id}"
    assert body["quote_id"] == "q_1" and body["seal"] == "a" * 64
    assert approved.json()["receipt"]["status"] == "dispatched"
    # Undo marks local receipt undone without making any upstream call.
    undone = client.post(f"/api/v1/pending-writes/{pending_id}/undo")
    assert undone.status_code == 200 and len(calls) == 1
    assert undone.json()["status"] == "undone"

    # Zero auto submit blocks review confirm or submit strings even under auto mode.
    (tmp_path / "permissions.toml").write_text('mode = "auto"')
    old_settings = state.permissions.settings
    state.permissions.settings = replace(old_settings, config_dir=tmp_path)
    try:
        denied = dispatch_tool(
            "ace_lab_master_propose_switch_strategy",
            {
                "run_id": "run_1",
                "expected_revision": 3,
                "title": "Bad",
                "idempotency_key": "k2",
                "strategy_id": "evolution",
                "params": {},
                "seed": 1,
                "term_ids": [],
                "reason": "review/batch-1/confirm",
            },
            state=state,
        )
    finally:
        state.permissions.settings = old_settings
    assert denied["error"]["code"] == "zero_auto_submit"
