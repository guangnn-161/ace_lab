"""Tests for Master SuperAlphas bridge, governance, MCP tools, migration, and Executive Overview."""

import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from ace_lab.bridge.katyusha import BridgeError
from ace_lab.bridge.master_super import MasterSuperBridge, validate_master_super_proposal
from ace_lab.db.schema import init_db
from ace_lab.mcp_server.server import dispatch_tool, list_tool_descriptors
from ace_lab.orchestrator.supervisor import _DESKTOP_ENVIRONMENT

RANKED_TOP = {
    "POWER_POOL": [{"track": "POWER_POOL", "alpha_id": "pp1", "h_score": 91, "grade": "S"}],
    "REGULAR": [],
    "SUPER": [],
    "counts": {"POWER_POOL": 1},
}


def _mock_super_transport(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers, request.content))
        if request.url.path == "/api/master-super/vocab":
            return httpx.Response(200, json={"min_components": 10, "max_concurrency": 3})
        if request.url.path == "/api/master-super/strategies":
            return httpx.Response(200, json={"items": [{"strategy_id": "selection_sweep"}]})
        if request.url.path == "/api/master-super/runs" and request.method == "GET":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        if request.url.path == "/api/master-super/runs/r1/start":
            return httpx.Response(202, json={"run_id": "r1", "state": "RUNNING", "revision": 3})
        if request.url.path == "/api/analytics/executive":
            return httpx.Response(
                200,
                json={
                    "sim_totals": {
                        "total": 12,
                        "regular_total": 10,
                        "super_total": 2,
                        "passed": 3,
                        "regular_passed": 2,
                        "super_passed": 1,
                        "pass_rate": 0.25,
                    },
                    "by_region_delay": [],
                    "best_passing": [],
                    "ranked_top": RANKED_TOP,
                    "funnel": {"fields": 100, "expressions": 12, "simulated": 12, "passed": 3},
                    "quality": {"dead_cores_active": 0, "blacklisted_fields_active": 0},
                    "tracks": {
                        "REGULAR": {"staged": 1, "classified": 1},
                        "POWER_POOL": {"staged": 0, "classified": 0},
                        "ATOM": {"staged": 0, "classified": 0},
                    },
                    "master_regular": {
                        "total_runs": 1,
                        "active_runs": 0,
                        "attention_runs": 1,
                        "send_used": 2,
                        "send_cap": 10,
                        "runs": [],
                    },
                    "master_super": {
                        "total_runs": 1,
                        "active_runs": 0,
                        "attention_runs": 0,
                        "send_used": 0,
                        "send_cap": 5,
                        "total_pairs": 4,
                        "usable_selections": 2,
                        "runs": [],
                    },
                },
            )
        if request.url.path == "/api/healthz":
            return httpx.Response(200, json={"ok": True, "version": "2.0"})
        if request.url.path == "/api/session/status":
            return httpx.Response(200, json={"ok": True, "remaining": 300, "display_name": "Tester"})
        if request.url.path == "/api/meta/capabilities":
            return httpx.Response(
                200,
                json={
                    "memetic_enabled": False,
                    "evolution_live_enabled": False,
                    "adaptive_search_enabled": False,
                    "campaign_live_enabled": False,
                    "campaign_admission_enabled": False,
                    "telegram_enabled": False,
                    "campaign_service_configured": False,
                    "version": "2.0",
                    "active_jobs": 0,
                },
            )
        return httpx.Response(200, json={"ok": True})

    return httpx.MockTransport(handler)


def test_validate_super_proposal_and_zero_auto_submit():
    seal = "a" * 64
    ok = validate_master_super_proposal(
        "start", {"run_id": "r1", "expected_revision": 2, "quote_id": "q1", "seal": seal}
    )
    assert ok["quote_id"] == "q1"

    sw = validate_master_super_proposal(
        "switch_strategy",
        {
            "run_id": "r1",
            "expected_revision": 3,
            "strategy_id": "adaptive_tpe_map",
            "params": {"explore_trials": 5},
            "seed": 42,
            "reason": "Explore MAP-Elites",
        },
    )
    assert sw["strategy_id"] == "adaptive_tpe_map"

    with pytest.raises(ValueError, match="zero_auto_submit"):
        validate_master_super_proposal(
            "pause", {"run_id": "r1", "expected_revision": 0, "submit": True}
        )
    with pytest.raises(ValueError):
        validate_master_super_proposal(
            "switch_strategy",
            {
                "run_id": "r1",
                "expected_revision": 0,
                "strategy_id": "bad_engine",
                "params": {},
                "seed": 0,
                "reason": "nope",
            },
        )


def test_master_super_bridge_guards(settings):
    seen = []
    bridge = MasterSuperBridge(settings, transport=_mock_super_transport(seen))
    assert bridge.vocab()["min_components"] == 10
    with pytest.raises(BridgeError) as exc:
        bridge.stage(
            "r1",
            request_id="req1",
            expected_revision=0,
            scope_ids=["s1"],
            selections=["/submit"],
        )
    assert exc.value.code == "ZERO_AUTO_SUBMIT"


def test_super_proposal_db_migration(tmp_path):
    db_path = tmp_path / "legacy.db"
    init_db(db_path)
    # Downgrade pending_writes CHECK to pre-super constraint, verify init_db migrates cleanly.
    with closing(sqlite3.connect(db_path)) as db, db:
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='pending_writes'"
        ).fetchone()[0]
        old_sql = sql.replace(",'super_proposal'", "")
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("DROP TABLE pending_writes")
        db.execute(old_sql)
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as db:
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='pending_writes'"
        ).fetchone()[0]
        assert "'super_proposal'" in sql


def test_overview_and_super_mcp_tools(client, tmp_path):
    seen = []
    transport = _mock_super_transport(seen)
    state = client.app.state
    state.studio_proxy_transport = transport
    state.bridge = type(state.bridge)(state.settings)
    state.bridge.transport = transport
    state.master_super = MasterSuperBridge(state.settings, transport=transport)
    state.pending.master_super = state.master_super

    # Use isolated config dir so permissions.toml in repo is never mutated.
    proj = state.workspace.create_project("OverviewTest")
    pid = proj["id"]
    thread = state.supervisor.create_thread(pid, "Lead", agent_id="mock-acp", persona_id="analyst")
    tid = thread["id"]

    names = {t["name"] for t in list_tool_descriptors()}
    assert "ace_lab_lab_overview" in names
    assert "ace_lab_alpha_leaderboard" in names
    assert "ace_lab_alpha_dossier" in names
    assert "ace_lab_local_pnl_corr" in names
    assert "ace_lab_super_vocab" in names
    assert "ace_lab_super_components" in names
    assert "ace_lab_super_propose_start" in names
    assert "ace_lab_super_propose_preview_selections" in names
    assert len([n for n in names if n.startswith("ace_lab_super_")]) == 25

    res = client.get(f"/api/v1/projects/{pid}/overview")
    assert res.status_code == 200
    body = res.json()
    assert body["brain_calls"] == 0
    assert body["executive"]["sim_totals"]["total"] == 12
    assert body["executive"]["ranked_top"] == RANKED_TOP
    assert body["executive"]["master_super"]["total_pairs"] == 4
    assert any(a["code"] == "master_regular_attention" for a in body["attention_alerts"])

    # MCP lab_overview & super_vocab & super_propose_start -> approve!
    ov = dispatch_tool("ace_lab_lab_overview", {}, state=state, project_id=pid, thread_id=tid)
    assert ov["project"]["id"] == pid and ov["brain_calls"] == 0
    assert ov["executive"]["ranked_top"] == RANKED_TOP

    voc = dispatch_tool("ace_lab_super_vocab", {}, state=state, project_id=pid, thread_id=tid)
    assert voc["min_components"] == 10

    prop = dispatch_tool(
        "ace_lab_super_propose_start",
        {
            "run_id": "r1",
            "expected_revision": 2,
            "title": "Start SuperAlpha Round 1",
            "idempotency_key": "sp-start-1",
            "quote_id": "q1",
            "seal": "b" * 64,
        },
        state=state,
        project_id=pid,
        thread_id=tid,
    )
    assert prop["status"] == "pending"
    approved = state.pending.approve(prop["pending_write_id"])
    assert approved["status"] == "approved"
    assert json.loads(approved["payload_json"])["action"] == "start"
    assert any(m == "POST" and p == "/api/master-super/runs/r1/start" for m, p, _, _ in seen)

    # Read-only critic cannot call super_stage or super_propose_start.
    critic = state.supervisor.create_thread(
        pid, "Critic", agent_id="mock-acp", persona_id="critic", requested_access="read"
    )
    denied = dispatch_tool(
        "ace_lab_super_propose_pause",
        {
            "run_id": "r1",
            "expected_revision": 2,
            "title": "Pause",
            "idempotency_key": "sp-pause-denied",
        },
        state=state,
        project_id=pid,
        thread_id=critic["id"],
    )
    assert denied.get("isError") is True and denied["error"]["code"] == "access_denied"


def test_alpha_leaderboard(client):
    state = client.app.state
    pid = state.workspace.create_project("Rankings")["id"]
    requests = []

    def rankings(request):
        requests.append(request)
        track = request.url.params["track"]
        return httpx.Response(200, json={"track": track, "items": RANKED_TOP[track]})

    state.studio.transport = httpx.MockTransport(rankings)
    name = "ace_lab_alpha_leaderboard"
    defaults = {
        "track": "REGULAR",
        "preset": "h_margin_turn",
        "dedupe_clusters": True,
        "include_conflicts": True,
        "limit": 100,
    }
    filters = {
        "track": "POWER_POOL",
        "preset": "submit_ready",
        "region": "USA",
        "delay": 0,
        "readiness": "READY",
        "dedupe_clusters": False,
        "include_conflicts": False,
        "limit": 500,
    }
    for persona, args in (("analyst", {}), ("critic", filters)):
        tid = state.repo.create_thread(pid, "mock-acp", persona, persona_id=persona)["id"]
        result = dispatch_tool(name, args, state=state, project_id=pid, thread_id=tid)
        track = args.get("track", "REGULAR")
        assert result == {"track": track, "items": RANKED_TOP[track], "brain_calls": 0}
        request = requests[-1]
        assert request.method == "GET" and request.url.path == "/api/analytics/rankings"
        assert request.url.params == httpx.QueryParams(args or defaults)

    for limit in (0, 501, True):
        with pytest.raises(ValueError):
            state.studio.alpha_rankings(limit=limit)
        invalid = dispatch_tool(name, {"limit": limit}, state=state, project_id=pid, thread_id=tid)
        assert invalid["error"]["code"] == "invalid_arguments"
    denied = dispatch_tool(
        name, {**filters, "region": "/submit"}, state=state, project_id=pid, thread_id=tid
    )
    assert denied["error"]["code"] == "zero_auto_submit"
    assert len(requests) == 2


def test_alpha_pipeline(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("Pipeline")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Analyst")["id"]
    requests = []
    dossier = {"submission_tests": [], "yearly": [], "h_score": 80}
    corr = {"matrix": [[1, 0.2], [0.2, 1]], "missing_dates": []}

    def respond(request):
        requests.append(request)
        if request.url.path == "/api/analytics/alpha/missing/dossier":
            return httpx.Response(404)
        return httpx.Response(200, json=dossier if request.method == "GET" else corr)

    def call(tool, **args):
        return dispatch_tool("ace_lab_" + tool, args, state=state, project_id=pid, thread_id=tid)

    state.studio.transport = httpx.MockTransport(respond)
    assert call("alpha_dossier", alpha_id="a-1_") == {**dossier, "brain_calls": 0}
    assert requests[-1].url.path == "/api/analytics/alpha/a-1_/dossier"
    missing = call("alpha_dossier", alpha_id="missing")
    assert missing["error"]["code"] == "not_found" and missing["brain_calls"] == 0
    for options in ({}, {"threshold": 1}):
        result = call("local_pnl_corr", alpha_ids=[" a1 ", "a2"], **options)
        assert result == {**corr, "brain_calls": 0}
        request = requests[-1]
        assert request.method == "POST" and request.url.path == "/api/analytics/local-corr"
        assert json.loads(request.content) == {
            "alpha_ids": ["a1", "a2"],
            "threshold": options.get("threshold", 0.7),
        }

    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "private-rpc")
    ids = ["a1", "private-rpc"]
    for result in (state.studio.local_pnl_corr(ids), call("local_pnl_corr", alpha_ids=ids)):
        assert result["error"]["code"] == "secret_forbidden" and result["brain_calls"] == 0
    with pytest.raises(BridgeError) as exc:
        state.studio._request("test", body={"nested": [{"values": (1, "private-rpc")}]})
    assert exc.value.code == "secret_forbidden"
    assert len(requests) == 4


def test_alpha_pipeline_validation(client):
    studio = client.app.state.studio
    studio.transport = httpx.MockTransport(lambda req: pytest.fail("Unexpected request"))
    for alpha_id in (None, "", " a1", "../a", "a/b", "a" * 65):
        with pytest.raises(ValueError, match="Invalid alpha_id"):
            studio.alpha_dossier(alpha_id)
    for ids in ("ab", ["a"], ["a"] * 61, ["a", " "], ["a", 1], ["a", "../b"]):
        with pytest.raises(ValueError):
            studio.local_pnl_corr(ids)
    for threshold in (True, "0.7", 0, -1, 1.1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="Invalid threshold"):
            studio.local_pnl_corr(["a", "b"], threshold)


def test_desktop_data_contract():
    for phrase in (
        "ace_lab_alpha_leaderboard",
        "ace_lab_alpha_dossier",
        "ace_lab_local_pnl_corr",
        "SQLite-first",
        "NEVER generate .xlsx",
        "unless the user explicitly asks for an Excel file",
    ):
        assert phrase in _DESKTOP_ENVIRONMENT
