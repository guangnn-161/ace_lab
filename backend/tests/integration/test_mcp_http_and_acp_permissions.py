import asyncio
import json
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from ace_lab import __version__
from ace_lab.api.app import create_app
from ace_lab.mcp_server.server import WEBVIEW_GUIDANCE, dispatch_tool
from ace_lab.orchestrator.acp_client import ACPClient
from ace_lab.orchestrator.supervisor import SUBMISSION_GUIDANCE, _Active, _Turn
from fastapi.testclient import TestClient

URL = "/api/v1/mcp"
PROJECT = "X-Ace-Lab-Project-Id"
THREAD = "X-Ace-Lab-Thread-Id"


@pytest.fixture
def local(settings):
    with TestClient(create_app(settings), client=("127.0.0.1", 1234)) as client:
        yield client


def rpc(client, method, params=None, headers=None):
    body = {"jsonrpc": "2.0", "id": 0, "method": method, "params": params or {}}
    return client.post(URL, json=body, headers=headers)


def test_mcp_protocol(local):
    info = {"name": "ace-lab", "version": __version__}
    caps = {"tools": {"listChanged": False}}
    init = rpc(local, "initialize", {"protocolVersion": "2025-03-26"}, {THREAD: "t"})
    assert init.headers["Mcp-Session-Id"] == "t"
    assert init.json() == {
        "jsonrpc": "2.0",
        "id": 0,
        "result": {"protocolVersion": "2025-03-26", "serverInfo": info, "capabilities": caps},
    }
    default = rpc(local, "initialize")
    UUID(default.headers["Mcp-Session-Id"])
    assert default.json()["result"]["protocolVersion"] == "2025-06-18"
    assert rpc(local, "server/discover").json()["result"] == {**info, "capabilities": caps}
    assert rpc(local, "ping").json()["result"] == {}
    assert rpc(local, "notifications/initialized").status_code == 202
    assert local.post(URL, json={"jsonrpc": "2.0", "method": "ping"}).status_code == 202
    tools = rpc(local, "tools/list").json()["result"]["tools"]
    assert len(tools) == 85
    assert {t["name"] for t in tools if t["name"].startswith("ace_lab_hub_")} == {
        "ace_lab_hub_overview", "ace_lab_hub_propose_stage",
        "ace_lab_hub_propose_review", "ace_lab_hub_propose_dispatch",
    }
    assert rpc(local, "missing").json()["error"]["code"] == -32601
    invalid = local.post(URL, content=b"{")
    assert invalid.status_code == 400 and invalid.json()["error"]["code"] == -32700
    assert local.get(URL).status_code == local.delete(URL).status_code == 405
    with TestClient(local.app, client=("192.0.2.1", 1234)) as remote:
        assert rpc(remote, "initialize").status_code == 403


def test_http_tool_scope_and_critic(local, monkeypatch):
    state = local.app.state
    pid = state.workspace.create_project("HTTP")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    critic = state.repo.create_thread(pid, "mock-acp", "Critic", persona_id="critic")["id"]
    headers = {PROJECT: pid, THREAD: tid}
    monkeypatch.delenv("ACE_LAB_HOME")
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    monkeypatch.setenv("ACE_LAB_URL", "http://127.0.0.1:1")
    assert dispatch_tool("ace_lab_studio_context", {}, state=state)["isError"]

    def tabs():
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return {"tabs": [{"id": "one"}]}

    state.webview = Mock(available=True)
    state.webview.list_tabs.side_effect = tabs

    def call(scope, name="studio_context", **arguments):
        params = {"name": "ace_lab_" + name, "arguments": arguments}
        result = rpc(local, "tools/call", params, scope).raise_for_status().json()["result"]
        data = result["structuredContent"]
        assert result["content"] == [{"type": "text", "text": json.dumps(data)}]
        assert result["isError"] is data.get("isError", False)
        return data

    assert call(headers, "webview_list") == {"tabs": [{"id": "one"}]}
    assert call(headers)["context"] == state.studio.get_context(pid)
    for scope in ({PROJECT: pid}, {THREAD: tid}, {PROJECT: "", THREAD: tid}):
        res = rpc(local, "tools/call", {"name": "ace_lab_studio_context"}, scope)
        assert res.status_code == 400 and res.json()["error"]["code"] == -32602
    for scope in ({PROJECT: "bad", THREAD: tid}, {PROJECT: pid, THREAD: "missing"}):
        assert call(scope)["error"]["code"] == "access_denied"
    readonly = {PROJECT: pid, THREAD: critic}
    state.studio.transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    assert call(readonly, "alpha_dossier", alpha_id="a1") == {"brain_calls": 0}
    assert call(readonly, "local_pnl_corr", alpha_ids=["a1", "a2"]) == {"brain_calls": 0}
    assert call(readonly, "webview_act", action="click")["error"]["code"] == "access_denied"
    stage = call(readonly, "studio_stage_expressions", expressions=["rank(close)"])
    assert stage["error"]["code"] == "access_denied"


def adapter(state, pid, tid, permission):
    return ACPClient(
        state.routing.command("mock-acp"),
        state.settings,
        pid,
        tid,
        str(state.settings.home),
        permission,
        lambda _: None,
    )


@pytest.mark.parametrize(
    "caps,pid,http",
    [
        ({"agentCapabilities": {"mcpCapabilities": {"http": True}}}, "p", True),
        ({"agent_capabilities": {"mcp_capabilities": {"http": True}}}, "p", True),
        ({"agentCapabilities": {"mcpCapabilities": {"http": True}}}, "", False),
        ({}, "p", False),
    ],
)
def test_acp_transport(local, caps, pid, http):
    state = local.app.state
    with closing(adapter(state, pid, "t", state.permissions.evaluator)) as acp:
        acp._call = Mock(side_effect=[caps, {"sessionId": "s"}, {}])
        assert acp.initialize() == caps
        acp.session_new()
        acp.session_load("s")
        for request in acp._call.call_args_list[1:]:
            (server,) = request.args[1]["mcpServers"]
            if http:
                assert server == {
                    "type": "http",
                    "name": "ace-lab",
                    "url": "http://127.0.0.1:8788/api/v1/mcp",
                    "headers": [{"name": PROJECT, "value": pid}, {"name": THREAD, "value": "t"}],
                }
            else:
                assert "type" not in server and server["args"] == ["-m", "ace_lab", "mcp"]
                env = {e["name"]: e["value"] for e in server["env"]}
                assert env["ACE_LAB_URL"] == acp.backend_url


@pytest.mark.parametrize("persona", [None, "critic"])
def test_acp_permission(local, persona):
    state = local.app.state
    pid = state.workspace.create_project("Permissions")["id"]
    thread = state.repo.create_thread(pid, "mock-acp", "Agent", persona_id=persona)
    turn = _Turn(state.supervisor, thread, _Active())
    handler = Mock(wraps=turn.permission)
    with closing(adapter(state, pid, thread["id"], handler)) as acp:

        def permission(title, raw):
            tool = {"kind": "execute", "title": title, "rawInput": raw}
            return acp._permission({"toolCall": tool})["decision"]

        name = "ace_lab_webview_inspect"
        raw = {"ServerName": "ace-lab", "ToolName": name, "Arguments": {}}
        assert permission("MCP Tool " + name, raw) == "allow"
        handler.assert_called_with(name, "read", {})
        for prefix in ("", "MCP Tool ", "mcp__ace-lab__", "ace_lab/"):
            assert permission(prefix + name, {"Arguments": {"tab_id": "1"}}) == "allow"
            handler.assert_called_with(name, "read", {"tab_id": "1"})
        assert permission("ace-lab:ace_lab_studio_fields", {}) == "allow"
        external = {"ServerName": "chrome-devtools", "ToolName": "list_pages"}
        assert permission("MCP Tool list_pages", external) == "deny"
        assert permission("MCP Tool " + name, external) == "deny"
        assert permission("ace_lab_webview_act", external) == "deny"
        assert permission("mcp__vnstock__" + name, {}) == "deny"
        assert permission("MCP Tool ace_lab_unknown", {}) == "deny"
        act = {**raw, "ToolName": "ace_lab_webview_act", "Arguments": {"action": "click"}}
        assert permission("MCP Tool ace_lab_webview_act", act) == ("deny" if persona else "allow")


def test_stale_session_handoff(local, monkeypatch):
    state = local.app.state
    pid = state.workspace.create_project("Resume")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Resume")["id"]
    state.repo.update_thread(tid, acp_session_id="stale")
    state.repo.add_message(tid, "assistant", "Previous answer")
    load = Mock(side_effect=RuntimeError("stale session"))
    monkeypatch.setattr(ACPClient, "session_load", load)
    prompt = Mock(return_value={"stopReason": "end_turn"})
    monkeypatch.setattr(ACPClient, "session_prompt", prompt)
    result = state.supervisor.send_message(tid, "Resume now")
    load.assert_called_once_with("stale")
    assert result["thread"]["status"] == "ready"
    assert result["thread"]["acp_session_id"] not in (None, "stale")
    text = prompt.call_args.args[0]
    assert "[Conversation Handoff Summary]" in text and "Previous answer" in text
    assert text.count("Resume now") == 1 and not state.repo.kv_get("thread.handoff." + tid)
    assert text.index("[ACE Lab Desktop Environment]") < text.index("Skills: ")
    assert all(token not in text for token in ("role=solo", "persona=default", "access=read_write"))
    assert "ace_lab_webview_list" in text and "chrome-devtools" in text
    assert "ace_lab_studio_*" in text and "zero auto-submit" in text


@pytest.fixture
def prompt(monkeypatch):
    capture = Mock(return_value={"stopReason": "end_turn"})
    monkeypatch.setattr(ACPClient, "session_prompt", capture)
    return capture


def test_acp_context_delta(local, prompt, monkeypatch):
    state = local.app.state
    pid = state.workspace.create_project("Research")["id"]
    thread = state.repo.create_thread(pid, "mock-acp", "Test", persona_id="analyst", access="read")
    tid = thread["id"]
    monkeypatch.setattr(
        state.workspace,
        "settings",
        replace(state.settings, katyusha_token="private-one", webview_rpc_token="private-two"),
    )

    def send(content):
        thread = state.supervisor.send_message(tid, content)["thread"]
        assert thread["status"] == "ready", thread
        prefix, marker, user = prompt.call_args.args[0].partition("User:\n")
        assert marker and user == content
        return thread["acp_session_id"], prefix

    session, first = send("first")
    assert session
    assert first.startswith("[ACE Lab Desktop Environment]")
    assert "persona=analyst access=read" in first and "role=solo" not in first
    assert "Skills: 13 enabled (ace_lab_list_skills / ace_lab_playbook) · ★: " in first
    assert "ace-research-guide" in first
    assert "[ACE Lab Context] Project: Research" in first

    state.repo.kv_set("ui.view." + pid, {"route": "studio", "active_tab": "results"})
    state.repo.kv_set(
        "studio.context." + pid,
        {
            "region": "USA",
            "delay": 0,
            "universe": "TOP3000",
            "neutralization": "SECTOR",
            "active_master_run_id": "master-private-one",
            "active_super_run_id": "super-private-two",
        },
    )
    resumed, second = send("second")
    assert resumed == session and len(second) <= 220
    assert second.startswith("[ACE Lab Context] ")
    assert second == (
        "[ACE Lab Context] Project: Research | View: studio/results | "
        "Scope: USA D0 TOP3000 SECTOR | Active Run: master-[REDACTED], super-[REDACTED]\n\n"
    )

    state.skills.set_project_skills(pid, [])
    resumed, update = send("third")
    assert resumed == session
    assert update.startswith("[ACE Lab Context Update]\n[ACE Lab Desktop Environment]")
    assert update.index("[ACE Lab Desktop Environment]") < update.index("persona=analyst")
    assert "Skills: none enabled" in update and "ace-research-guide" not in update
    assert send("fourth") == (session, second)

    state.repo.update_thread(tid, acp_session_id="different")
    changed, fresh = send("fifth")
    assert changed == "different" and fresh.startswith("[ACE Lab Desktop Environment]")


@pytest.mark.parametrize(
    "failure,status", [(TimeoutError(), "error"), ({"stopReason": "cancelled"}, "stopped")]
)
def test_acp_context_retry(local, prompt, failure, status):
    state = local.app.state
    pid = state.workspace.create_project("Retry")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Retry", access="read")["id"]
    prompt.side_effect = [failure, {"stopReason": "end_turn"}]
    failed = state.supervisor.send_message(tid, "first")["thread"]
    assert failed["status"] == status and failed["acp_session_id"]
    assert state.repo.kv_get("thread.ctx." + tid) is None
    retried = state.supervisor.send_message(tid, "retry")["thread"]
    assert retried["status"] == "ready" and retried["acp_session_id"] == failed["acp_session_id"]
    assert prompt.call_args.args[0].startswith("[ACE Lab Desktop Environment]")
    assert state.repo.kv_get("thread.ctx." + tid)["session_id"] == retried["acp_session_id"]


def test_acp_context_handoff_and_switch(local, prompt):
    state = local.app.state
    pid = state.workspace.create_project("Handoff")["id"]
    tid = state.repo.create_thread(pid, "codex-acp", "Switch")["id"]
    state.repo.kv_set("thread.ctx." + tid, {"session_id": "old", "hash": "old"})
    state.supervisor.switch_thread_model(tid, agent_id="mock-acp")
    assert state.repo.kv_get("thread.ctx." + tid) is None
    assert state.repo.kv_get("thread.handoff." + tid) is True
    state.supervisor.send_message(tid, "start")
    first = prompt.call_args.args[0]
    assert first.startswith("[ACE Lab Desktop Environment]")
    prefix = first[:first.index("User:\n")]
    for guidance in (WEBVIEW_GUIDANCE, SUBMISSION_GUIDANCE):
        assert prefix.count(guidance) == 1
        prefix = prefix.replace(guidance, "")
    assert len(prefix) <= 600
    assert "Skills: 13 enabled (ace_lab_list_skills / ace_lab_playbook)\n" in first
    assert "[Conversation Handoff Summary]" not in first
    assert not state.repo.kv_get("thread.handoff." + tid)

    state.repo.add_message(tid, "assistant", "Previous answer")
    state.repo.kv_set("thread.handoff." + tid, True)
    state.supervisor.send_message(tid, "resume")
    resumed = prompt.call_args.args[0]
    assert resumed.startswith("[Conversation Handoff Summary]") and "Previous answer" in resumed
    assert "[ACE Lab Desktop Environment]" in resumed
    assert not state.repo.kv_get("thread.handoff." + tid)
    state.supervisor.send_message(tid, "again")
    later = prompt.call_args.args[0]
    assert later.startswith("[ACE Lab Context] ") and len(later) <= 220
