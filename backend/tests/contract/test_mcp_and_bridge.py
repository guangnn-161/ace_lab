import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from threading import Timer

import httpx
import pytest

INPUTS = {
    "studio_context": "",
    "studio_datasets": "region? delay? universe? category? search? limit?",
    "studio_fields": "dataset_id? region? delay? universe? field_type? search? limit?",
    "studio_validate_expr": "expression region? delay? universe?",
    "studio_results": "region? status? min_sharpe? limit?",
    "studio_triage": "run_id?",
    "alpha_leaderboard": (
        "track? preset? region? delay? readiness? dedupe_clusters? include_conflicts? limit?"
    ),
    "alpha_dossier": "alpha_id",
    "local_pnl_corr": "alpha_ids threshold?",
    "studio_stage_expressions": "expressions hypothesis? replace?",
    "get_project": "",
    "list_notes": "limit?",
    "read_note": "slug",
    "propose_note": "title slug body idempotency_key",
    "propose_memory": "title lesson rationale idempotency_key",
    "propose_watch": "watch_id title script schedule idempotency_key",
    "dashboard_draft": "slug title blocks idempotency_key",
    "playbook": "name",
    "list_skills": "",
    "skill": "name component?",
    "split": "mode parts verifier_agent_id?",
    "run_gate": "research_item_id gate_name payload?",
    "ui_view": "",
    "ui_cmd": "action target payload?",
    "katyusha_overview": "",
    "propose_bridge_action": "title action region params idempotency_key",
    "katyusha_query": "tool region params?",
    "hub_overview": "region?",
    "hub_propose_stage": "alpha_id track region title idempotency_key idea_rationale? priority_order? live_classify?",
    "hub_propose_review": "region selected_alpha_ids title idempotency_key daily_cap?",
    "hub_propose_dispatch": "batch_id batch_hash pool_hash alpha_ids track title idempotency_key rationale?",
    "master_strategies": "",
    "master_runs": "state? limit? cursor?",
    "master_run": "run_id",
    "master_candidates": "run_id state? scope_id? limit? cursor?",
    "master_evaluations": "run_id candidate_id? scope_id? limit? cursor?",
    "master_terms": "run_id candidate_id? limit? cursor?",
    "master_lineage": "run_id candidate_id limit? cursor?",
    "master_rounds": "run_id limit? cursor?",
    "master_evidence": "run_id evaluation_id? limit? cursor?",
    "master_preflight": "run_id selection",
    "master_create_run": "request_id draft",
    "master_import_history": "run_id request_id expected_revision sources dry_run",
    "master_stage_candidates": "run_id request_id expected_revision expressions scope_ids",
    "master_feed": "run_id request_id expected_revision scope_ids dataset_ids field_ids preview spec?",
    "master_quote": "run_id request_id expected_revision selection",
    "master_propose_start": "run_id expected_revision title idempotency_key quote_id seal",
    "master_propose_pause": "run_id expected_revision title idempotency_key",
    "master_propose_resume": "run_id expected_revision title idempotency_key quote_id? seal?",
    "master_propose_stop": "run_id expected_revision title idempotency_key",
    "master_propose_switch_strategy": (
        "run_id expected_revision title idempotency_key strategy_id params seed term_ids reason"
    ),
    "master_propose_reconcile": "run_id expected_revision title idempotency_key receipt_id",
    "master_propose_verify": "run_id expected_revision title idempotency_key quote_id seal",
    "master_propose_catalog_refresh": "run_id expected_revision title idempotency_key quote_id seal",
    "lab_overview": "",
    "super_vocab": "",
    "super_strategies": "",
    "super_runs": "state? limit? cursor?",
    "super_run": "run_id",
    "super_components": "run_id component_kind? limit? cursor?",
    "super_pairs": "run_id state? scope_id? limit? cursor?",
    "super_evaluations": "run_id pair_id? scope_id? limit? cursor?",
    "super_map": "run_id",
    "super_rounds": "run_id limit? cursor?",
    "super_manifests": "run_id limit? cursor?",
    "super_evidence": "run_id limit? cursor?",
    "super_create_run": "request_id draft",
    "super_validate": "selections? combos? own_only?",
    "super_expand_templates": "templates variables paired? max_expressions?",
    "super_stage": "run_id request_id expected_revision scope_ids selections? combos? own_only? auto_pair?",
    "super_import_history": "run_id request_id expected_revision dry_run? limit?",
    "super_source_manifest": "run_id request_id expected_revision study_key as_of selection combo scope_id members excluded?",
    "super_quote": "run_id request_id expected_revision selection",
    "super_propose_start": "run_id expected_revision title idempotency_key quote_id seal",
    "super_propose_pause": "run_id expected_revision title idempotency_key",
    "super_propose_resume": "run_id expected_revision title idempotency_key quote_id? seal?",
    "super_propose_stop": "run_id expected_revision title idempotency_key",
    "super_propose_switch_strategy": "run_id expected_revision title idempotency_key strategy_id params seed reason",
    "super_propose_reconcile": "run_id expected_revision title idempotency_key receipt_id",
    "super_propose_preview_selections": "run_id expected_revision title idempotency_key quote_id seal",
    "webview_list": "",
    "webview_inspect": "tab_id? max_text_chars?",
    "webview_screenshot": "tab_id?",
    "webview_open": "url activate?",
    "webview_act": "action tab_id? ref? selector? value? key? delta_y? timeout_ms?",
}
WRITES = (
    "studio_stage_expressions",
    "propose_bridge_action",
    "propose_note",
    "propose_memory",
    "propose_watch",
    "dashboard_draft",
    "split",
    "ui_cmd",
    "webview_open",
    "webview_act",
    "hub_propose_stage",
    "hub_propose_review",
    "hub_propose_dispatch",
    "master_create_run",
    "master_import_history",
    "master_stage_candidates",
    "master_feed",
    "master_quote",
    "master_propose_start",
    "master_propose_pause",
    "master_propose_resume",
    "master_propose_stop",
    "master_propose_switch_strategy",
    "master_propose_reconcile",
    "master_propose_verify",
    "master_propose_catalog_refresh",
    "super_create_run",
    "super_validate",
    "super_expand_templates",
    "super_stage",
    "super_import_history",
    "super_source_manifest",
    "super_quote",
    "super_propose_start",
    "super_propose_pause",
    "super_propose_resume",
    "super_propose_stop",
    "super_propose_switch_strategy",
    "super_propose_reconcile",
    "super_propose_preview_selections",
)
OUTPUTS = {
    "catalog_search": "items status source",
    "alpha_dossier": "dossier links status",
    "staging_summary": "items coverage",
    "preflight_check": "source_refs",
    "radar_status": "snapshot status",
    "job_status": "id status receipt blockers",
    "cost_roi_summary": "branches coverage",
    "playbook_query": "items version",
}


@pytest.fixture
def scope(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("MCP")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    return state, pid, tid


def test_schemas_and_denials(scope, monkeypatch):
    from ace_lab.mcp_server.server import dispatch_tool, list_tool_descriptors

    state, pid, _ = scope
    tools = list_tool_descriptors()
    assert len(tools) == 85 and {t["name"] for t in tools} == {"ace_lab_" + key for key in INPUTS}
    for tool in tools:
        fields = INPUTS[tool["name"][8:]].split()
        schema = tool["inputSchema"]
        assert set(schema["properties"]) == {f.rstrip("?") for f in fields}
        assert set(schema["required"]) == {f for f in fields if not f.endswith("?")}
        assert schema["additionalProperties"] is False
        assert tool["annotations"]["readOnlyHint"] == (tool["name"][8:] not in WRITES)
        if tool["name"] == "ace_lab_propose_bridge_action":
            assert schema["properties"]["action"]["enum"] == [
                "katyusha_queue_enqueue",
                "katyusha_osmosis_preview",
                "stage_draft",
            ]
    critic = state.repo.create_thread(pid, "mock-acp", "Critic", persona_id="critic")["id"]
    monkeypatch.setenv("ACE_LAB_THREAD_ID", critic)
    for name in WRITES:
        assert dispatch_tool("ace_lab_" + name, {})["error"]["code"] == "access_denied"
    for key in ("access", "project_id", "thread_id"):
        assert dispatch_tool("ace_lab_ui_view", {key: "spoof"})["isError"]
    assert dispatch_tool("ace_lab_read_note", {"slug": "../private"})["isError"]
    assert (
        dispatch_tool("ace_lab_katyusha_query", {"tool": "submit", "region": "USA"})["error"][
            "code"
        ]
        == "bridge_forbidden"
    )
    assert dispatch_tool("ace_lab_ui_view", {}) == {"view": None}
    calls = state.repo.list_rows("tool_calls", thread_id=critic)
    assert len(calls) == len(state.repo.list_rows("permission_log", thread_id=critic)) == 46
    assert all(row["source"] == "lab" for row in calls)
    assert all(row["outcome"] == "denied" for row in calls[:43])


def test_dispatch_scope_and_redaction(scope):
    from ace_lab.mcp_server.server import dispatch_tool

    state, pid, tid = scope
    other = state.workspace.create_project("Elsewhere")["id"]
    item = state.gates.create_item(other, "note", "test", "body", "me")
    args = {"research_item_id": item["id"], "gate_name": "overfit_check"}
    assert dispatch_tool("ace_lab_run_gate", args)["isError"]
    assert not state.repo.list_rows("gate_runs")
    state.workspace.write_note(pid, "test", "password=hunter2")
    assert "hunter2" not in dispatch_tool("ace_lab_read_note", {"slug": "test"})["content"]
    bad = dispatch_tool(
        "ace_lab_ui_cmd", {"action": "open", "target": "a", "payload": {"access": "read_write"}}
    )
    assert bad["isError"] and state.repo.kv_get("ui.cmd." + pid) is None
    assert dispatch_tool("ace_lab_ui_cmd", {"action": "open", "target": "a"})["status"] == "queued"
    assert state.repo.kv_get("ui.cmd." + pid)["target"] == "a"
    assert dispatch_tool("ace_lab_katyusha_query", {"tool": [], "region": "USA"})["isError"]
    assert (
        dispatch_tool("ace_lab_run_gate", {**args, "payload": {"result": 1}})["error"]["code"]
        == "gate_override_forbidden"
    )
    assert dispatch_tool("ace_lab_read_note", {"slug": False})["isError"]
    assert len(state.repo.list_rows("tool_calls", thread_id=tid)) == 7
    assert len(state.repo.list_rows("permission_log", thread_id=tid)) == 7


def test_stdio_all_tools(scope, client, monkeypatch):
    # Reserve a non-listening loopback port so stdio cannot reach a real Studio.
    import socket

    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    monkeypatch.setenv("ACE_LAB_KATYUSHA_URL", f"http://127.0.0.1:{port.getsockname()[1]}")
    monkeypatch.delenv("ACE_LAB_URL", raising=False)
    monkeypatch.delenv("ACE_LAB_WEBVIEW_RPC_TOKEN", raising=False)
    state, pid, tid = scope
    state.workspace.write_note(pid, "old", "# Heading")
    item = state.gates.create_item(pid, "note", "test", "body", "me")
    skill = state.skills.list_skills()[0]["id"]
    calls = {
        "studio_stage_expressions": {"expressions": ["rank(close)"]},
        "studio_context": {},
        "studio_datasets": {},
        "studio_fields": {},
        "studio_validate_expr": {"expression": "rank(close)"},
        "studio_results": {},
        "studio_triage": {},
        "alpha_leaderboard": {},
        "alpha_dossier": {"alpha_id": "a1"},
        "local_pnl_corr": {"alpha_ids": ["a1", "a2"], "threshold": 0.6},
        "get_project": {},
        "list_notes": {},
        "read_note": {"slug": "old"},
        "propose_note": {"slug": "new", "body": "hello", "title": "new", "idempotency_key": "1"},
        "propose_memory": {
            "title": "memory",
            "lesson": "x",
            "rationale": "y",
            "idempotency_key": "2",
        },
        "propose_watch": {
            "title": "watch",
            "script": "scripts/x.py",
            "schedule": "daily",
            "watch_id": "x",
            "idempotency_key": "3",
        },
        "dashboard_draft": {
            "slug": "d",
            "title": "dash",
            "blocks": [{"kind": "suggest", "width": 1}],
            "idempotency_key": "4",
        },
        "playbook": {"name": skill},
        "list_skills": {},
        "skill": {"name": skill},
        "split": {
            "mode": "sequential",
            "parts": [{"title": "part", "brief": "Review", "agent_id": "mock-acp"}],
        },
        "run_gate": {"research_item_id": item["id"], "gate_name": "overfit_check"},
        "ui_view": {},
        "ui_cmd": {"action": "open", "target": "notes"},
        "katyusha_overview": {},
        "propose_bridge_action": {
            "title": "Local",
            "action": "stage_draft",
            "region": "USA",
            "params": {},
            "idempotency_key": "5",
        },
        "katyusha_query": {"tool": "katyusha_queue_enqueue", "region": "USA"},
        "hub_overview": {},
        "hub_propose_stage": {
            "alpha_id": "a1", "track": "REGULAR", "region": "USA",
            "title": "Stage candidate", "idempotency_key": "hub1",
        },
        "hub_propose_review": {
            "region": "USA", "selected_alpha_ids": ["a1"],
            "title": "Review candidate", "idempotency_key": "hub2",
        },
        "hub_propose_dispatch": {
            "batch_id": "b1", "batch_hash": "a" * 64, "pool_hash": "b" * 64,
            "alpha_ids": ["a1"], "track": "REGULAR", "title": "Submit for human approval",
            "idempotency_key": "hub3",
        },
        "master_strategies": {},
        "master_runs": {},
        "master_run": {"run_id": "run_1"},
        "master_candidates": {"run_id": "run_1"},
        "master_evaluations": {"run_id": "run_1"},
        "master_terms": {"run_id": "run_1"},
        "master_lineage": {"run_id": "run_1", "candidate_id": "cand_1"},
        "master_rounds": {"run_id": "run_1"},
        "master_evidence": {"run_id": "run_1"},
        "master_preflight": {"run_id": "run_1", "selection": {"purpose": "ROUND"}},
        "master_create_run": {"request_id": "req_1", "draft": {"track": "REGULAR"}},
        "master_import_history": {
            "run_id": "run_1",
            "request_id": "req_2",
            "expected_revision": 0,
            "sources": [{"kind": "sim_results", "ref": "1"}],
            "dry_run": True,
        },
        "master_stage_candidates": {
            "run_id": "run_1",
            "request_id": "req_3",
            "expected_revision": 0,
            "expressions": ["rank(close)"],
            "scope_ids": ["scope_1"],
        },
        "master_feed": {
            "run_id": "run_1",
            "request_id": "req_4",
            "expected_revision": 0,
            "scope_ids": [],
            "dataset_ids": [],
            "field_ids": [],
            "preview": True,
            "spec": {"strategy": "forge", "count": 60},
        },
        "master_quote": {
            "run_id": "run_1",
            "request_id": "req_5",
            "expected_revision": 0,
            "selection": {"purpose": "ROUND"},
        },
        "master_propose_start": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Start",
            "idempotency_key": "mp1",
            "quote_id": "q_1",
            "seal": "a" * 64,
        },
        "master_propose_pause": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Pause",
            "idempotency_key": "mp2",
        },
        "master_propose_resume": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Resume",
            "idempotency_key": "mp3",
        },
        "master_propose_stop": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Stop",
            "idempotency_key": "mp4",
        },
        "master_propose_switch_strategy": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Switch",
            "idempotency_key": "mp5",
            "strategy_id": "evolution",
            "params": {},
            "seed": 7,
            "term_ids": [],
            "reason": "Explore variants",
        },
        "master_propose_reconcile": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Reconcile",
            "idempotency_key": "mp6",
            "receipt_id": "rc_1",
        },
        "master_propose_verify": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Verify",
            "idempotency_key": "mp7",
            "quote_id": "q_2",
            "seal": "b" * 64,
        },
        "master_propose_catalog_refresh": {
            "run_id": "run_1",
            "expected_revision": 0,
            "title": "Refresh",
            "idempotency_key": "mp8",
            "quote_id": "q_3",
            "seal": "c" * 64,
        },
        "lab_overview": {},
        "super_vocab": {},
        "super_strategies": {},
        "super_runs": {},
        "super_run": {"run_id": "srun_1"},
        "super_components": {"run_id": "srun_1"},
        "super_pairs": {"run_id": "srun_1"},
        "super_evaluations": {"run_id": "srun_1"},
        "super_map": {"run_id": "srun_1"},
        "super_rounds": {"run_id": "srun_1"},
        "super_manifests": {"run_id": "srun_1"},
        "super_evidence": {"run_id": "srun_1"},
        "super_create_run": {"request_id": "sr1", "draft": {}},
        "super_validate": {"selections": ["own"], "combos": ["1"]},
        "super_expand_templates": {"templates": ["own"], "variables": {}},
        "super_stage": {
            "run_id": "srun_1",
            "request_id": "sr2",
            "expected_revision": 0,
            "scope_ids": ["s1"],
            "selections": ["own"],
            "combos": ["1"],
        },
        "super_import_history": {
            "run_id": "srun_1",
            "request_id": "sr3",
            "expected_revision": 0,
        },
        "super_source_manifest": {
            "run_id": "srun_1",
            "request_id": "sr4",
            "expected_revision": 0,
            "study_key": "st1",
            "as_of": "2026-12-29T00:00:00Z",
            "selection": "own",
            "combo": "1",
            "scope_id": "s1",
            "members": [{"id": f"m{i}", "group": "g", "weight": "0.1"} for i in range(10)],
        },
        "super_quote": {
            "run_id": "srun_1",
            "request_id": "sr5",
            "expected_revision": 0,
            "selection": {"purpose": "SOURCE_SENSITIVITY", "study_key": "st1"},
        },
        "super_propose_start": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Start Super",
            "idempotency_key": "sp1",
            "quote_id": "sq1",
            "seal": "a" * 64,
        },
        "super_propose_pause": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Pause Super",
            "idempotency_key": "sp2",
        },
        "super_propose_resume": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Resume Super",
            "idempotency_key": "sp3",
        },
        "super_propose_stop": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Stop Super",
            "idempotency_key": "sp4",
        },
        "super_propose_switch_strategy": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Switch Super",
            "idempotency_key": "sp5",
            "strategy_id": "adaptive_tpe_map",
            "params": {},
            "seed": 1,
            "reason": "Explore",
        },
        "super_propose_reconcile": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Reconcile Super",
            "idempotency_key": "sp6",
            "receipt_id": "rc1",
        },
        "super_propose_preview_selections": {
            "run_id": "srun_1",
            "expected_revision": 0,
            "title": "Preview Super",
            "idempotency_key": "sp7",
            "quote_id": "sq2",
            "seal": "b" * 64,
        },
        "webview_list": {},
        "webview_inspect": {"tab_id": "tab"},
        "webview_screenshot": {},
        "webview_open": {"url": "https://example.org"},
        "webview_act": {"action": "click", "ref": "e1"},
    }
    with (
        port,
        client.websocket_connect("/ws/events") as socket,
        subprocess.Popen(
            [sys.executable, "-B", "-m", "ace_lab", "mcp"],
            cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as process,
    ):
        timer = Timer(150, process.kill)
        timer.start()

        def rpc(method, params, request_id=None):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if request_id is not None:
                message["id"] = request_id
            print(json.dumps(message), file=process.stdin, flush=True)
            if request_id is not None:
                response = json.loads(process.stdout.readline())
                assert response["id"] == request_id and "error" not in response
                return response["result"]

        def call(key, args):
            return rpc("tools/call", {"name": "ace_lab_" + key, "arguments": args}, key)

        try:
            rpc(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
                1,
            )
            rpc("notifications/initialized", {})
            assert len(rpc("tools/list", {}, 2)["tools"]) == 85
            assert calls.keys() == INPUTS.keys()
            for key, args in calls.items():
                result = call(key, args)
                data = json.loads(result["content"][0]["text"])
                if key.startswith("webview_"):
                    assert result["isError"] and data["error"]["code"] == "webview_unavailable"
                elif key == "katyusha_query":
                    assert result["isError"] and data["error"]["code"] == "bridge_forbidden"
                elif key in {"alpha_leaderboard", "alpha_dossier", "local_pnl_corr"}:
                    assert result["isError"] and data["error"]["code"] == "studio_offline"
                    assert data["brain_calls"] == 0
                elif key == "hub_overview" or (
                    key.startswith("studio_")
                    and key not in ("studio_stage_expressions", "studio_context")
                ) or (
                    key.startswith(("master_", "super_"))
                    and not key.startswith(("master_propose_", "super_propose_"))
                ):
                    assert result["isError"] and data["error"]["code"] == "studio_offline"
                else:
                    assert not result.get("isError"), (key, data)
                if key == "studio_context":
                    assert data["context"]["draft_expressions"][0]["expression"] == "rank(close)"
                if key == "katyusha_overview":
                    assert data["status"] == "offline" and data["brain_calls"] == 0
                if key == "lab_overview":
                    assert data["brain_calls"] == 0
                if key == "split":
                    assert len(data["children"]) == 1 and data["state"] == "done"
            repeat = call("propose_note", calls["propose_note"])
            assert repeat["structuredContent"]["deduplicated"]
            bad = call("ui_view", {"access": "read_write"})
            assert bad["isError"] and bad["structuredContent"]["error"]["code"] == "access_denied"
            process.stdin.close()
            assert process.wait(timeout=10) == 0
        finally:
            timer.cancel()
        # Final dispatch is always audited, even with project auto-approval disabled.
        assert {socket.receive_json()["event"] for _ in range(27)} == {
            "auto_approve.updated",
            "studio.context",
            "gate.completed",
            "pending.created",
            "ui.cmd",
        }
    assert len(state.repo.list_pending_writes(pid)) == 23
    entry, = state.auto_approve.get_state(pid)["recent_log"]
    assert entry["decision"] == "denied" and entry["reason"] == "zero_auto_submit"
    assert state.repo.kv_get(f"dash.draft.{pid}.d")["blocks"] == calls["dashboard_draft"]["blocks"]
    assert not (state.workspace.root(pid) / "notes/new.md").exists()
    assert len(state.repo.list_rows("permission_log", thread_id=tid)) == 87
    assert len(state.repo.list_rows("tool_calls", thread_id=tid)) == 87


@pytest.mark.parametrize("name,keys", OUTPUTS.items())
def test_schema_per_bridge_tool(settings, name, keys, caplog):
    from ace_lab.bridge.katyusha import BridgeError, KatyushaBridge

    token = "test-credential-93"
    data = {key: [] for key in keys.split()}
    data.update(brain_calls=0, echo=token)

    def handle(req):
        assert req.headers["authorization"] == "Bearer " + token
        assert "text/event-stream" in req.headers["accept"]
        assert req.url.path == "/api/ops-center/mcp/rpc"
        rpc = json.loads(req.content)
        assert rpc["method"] == "tools/call"
        assert rpc["params"] == {"name": "katyusha_" + name, "arguments": {"region": "USA"}}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": {"structuredContent": data}}
        )

    bridge = KatyushaBridge(
        replace(settings, katyusha_token=token), transport=httpx.MockTransport(handle)
    )
    result = bridge.query("katyusha_" + name, "USA")
    assert result["brain_calls"] == 0 and token not in json.dumps(result) + caplog.text
    for key in ["brain_calls", *keys.split()]:
        old = data.pop(key)
        with pytest.raises(BridgeError) as exc:
            bridge.query("katyusha_" + name, "USA")
        assert exc.value.code == "bridge_contract"
        data[key] = old
    for bad in [False, 1, "0"]:
        data["brain_calls"] = bad
        with pytest.raises(BridgeError) as exc:
            bridge.query("katyusha_" + name, "USA")
        assert exc.value.code == "bridge_contract"


@pytest.mark.parametrize(
    "failure,code",
    [
        (httpx.ConnectError, "bridge_offline"),
        (httpx.ConnectTimeout, "bridge_offline"),
        (httpx.ReadTimeout, "bridge_timeout"),
        (401, "bridge_auth"),
        (403, "bridge_auth"),
        (200, "bridge_contract"),
    ],
)
def test_bridge_errors(settings, failure, code):
    from ace_lab.bridge.katyusha import BridgeError, KatyushaBridge

    def handle(req):
        if isinstance(failure, int):
            return httpx.Response(failure, json={})
        raise failure("private detail")

    bridge = KatyushaBridge(settings, transport=httpx.MockTransport(handle))
    with pytest.raises(BridgeError) as exc:
        bridge.query("katyusha_radar_status", "USA")
    assert exc.value.code == code and "private detail" not in str(exc.value)
    assert bridge.status()["status"] == (
        "offline" if code in ("bridge_offline", "bridge_timeout") else "contract_error"
    )
    for name in (
        "submit",
        "apply",
        "katyusha_osmosis_preview",
        "katyusha_osmosis_apply",
        "katyusha_queue_enqueue",
        "unknown",
    ):
        with pytest.raises(BridgeError) as exc:
            bridge.query(name, "USA")
        assert exc.value.code == "bridge_forbidden"


def test_overview(client, studio):
    def observe():
        return client.get("/api/v1/bridge/katyusha/overview").raise_for_status().json()

    studio.session.update(ok=False, private="drop")
    locked = observe()
    assert locked["status"] == "online" and locked["capabilities"] is None
    assert locked["session"]["display_name"] is None and "private" not in locked["session"]
    assert studio.paths == ["/api/healthz", "/api/session/status?passive=true"]
    studio.session["ok"] = True
    result = observe()
    assert result["session"]["renew_required"] and result["capabilities"] == studio.capabilities
    assert result["latency_ms"] >= 0 and result["brain_calls"] == 0
    assert studio.paths[-1] == "/api/meta/capabilities"
    studio.expired = True
    race = observe()
    assert race["status"] == "online" and race["session"]["ok"] is False
    assert race["capabilities"] is None
    studio.session["ok"] = 1
    assert observe()["status"] == "contract_error"


def test_approved_arguments(client, studio):
    from ace_lab.bridge.katyusha import BridgeError

    execute = client.app.state.bridge.execute_approved_action
    preview = "katyusha_osmosis_preview"
    enqueue = "katyusha_queue_enqueue"
    plan = {"scope_key": "USA/D0", "plan_ref": {"kind": "plan", "id": "1"}}
    queue = {"alpha_id": "a", "check_kind": "PP", "source_ref": "r"}
    for tool, region, params in [
        ("stage_draft", "USA", {}),
        (enqueue, "../", queue),
        *[
            (enqueue, "USA", queue | invalid)
            for invalid in [
                {"priority": True},
                {"priority": 3},
                {"alpha_id": " "},
                {"check_kind": "other"},
                {"source_ref": {"kind": "x", "id": "1", "tool": "apply"}},
                {"extra": 1},
                {"region": "USA"},
                {"request_id": "x"},
                {"expected_revision": False},
            ]
        ],
        *[(preview, "usa", plan | {"scope_key": k}) for k in ("EUR/D1", "USA/D01", "usa/D1")],
    ]:
        with pytest.raises(BridgeError) as exc:
            execute(tool, region, params, "x")
        assert exc.value.code == "bridge_forbidden"
    assert not studio.paths
    for index, (tool, params, revision) in enumerate(
        [(enqueue, queue, 0), (preview, plan, 1), (preview, plan | {"expected_revision": 8}, 8)]
    ):
        result = execute(tool, "USA", params, str(index))
        assert "extra" not in result and result["brain_calls"] == 0
        assert studio.calls[-1]["params"]["arguments"]["expected_revision"] == revision


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "other"},
        {"jsonrpc": "1"},
        {"error": None},
        {"result": {"structuredContent": {"deduplicated": True, "brain_calls": 0}}},
        *[
            {"result": {"isError": False, "structuredContent": data}}
            for data in [
                {"deduplicated": True},
                {"deduplicated": 1, "brain_calls": 0},
                *[{"deduplicated": False, "brain_calls": cost} for cost in (False, 1, 0.0, "0")],
            ]
        ],
    ],
)
def test_unverified_dispatch(settings, bad):
    from ace_lab.bridge.katyusha import BridgeError, KatyushaBridge

    body = {
        "jsonrpc": "2.0",
        "id": "x",
        "result": {
            "isError": False,
            "structuredContent": {"deduplicated": False, "brain_calls": 0},
        },
    } | bad
    bridge = KatyushaBridge(settings, httpx.MockTransport(lambda _: httpx.Response(200, json=body)))
    with pytest.raises(BridgeError) as exc:
        bridge.execute_approved_action(
            "katyusha_queue_enqueue",
            "USA",
            {
                "alpha_id": "a",
                "source_ref": "r",
                "check_kind": "SELF",
            },
            "x",
        )
    assert exc.value.code == "bridge_contract"


@pytest.mark.parametrize(
    "status,body,code",
    [
        (401, {}, "bridge_auth"),
        (403, {}, "bridge_auth"),
        (403, {"detail": {"code": "POLICY_DENIED"}}, "bridge_policy_denied"),
        (200, {"error": {"data": {"code": "ACTION_DISABLED"}}}, "bridge_policy_denied"),
        (200, {"error": {"code": "STALE_REVISION"}}, "bridge_contract"),
        (
            200,
            {"result": {"isError": False, "structuredContent": {"brain_calls": 0}}},
            "bridge_contract",
        ),
    ],
)
def test_dispatch_error_mapping(settings, status, body, code):
    from ace_lab.bridge.katyusha import BridgeError, KatyushaBridge

    def respond(_):
        return httpx.Response(status, json={"id": "test", "jsonrpc": "2.0", **body})

    bridge = KatyushaBridge(settings, httpx.MockTransport(respond))
    with pytest.raises(BridgeError) as exc:
        bridge.execute_approved_action(
            "katyusha_osmosis_preview",
            "USA",
            {
                "scope_key": "USA/D1",
                "plan_ref": "r",
            },
            "test",
        )
    assert exc.value.code == code
