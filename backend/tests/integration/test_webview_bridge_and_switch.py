import json
import os
import sys
from dataclasses import replace

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.bridge.katyusha import BridgeError
from ace_lab.bridge.webview import WebViewBridge
from ace_lab.config import Settings
from ace_lab.mcp_server.server import dispatch_tool
from ace_lab.orchestrator.acp_client import ACPClient
from ace_lab.redaction import redact_text
from fastapi.testclient import TestClient


def test_rpc_settings_and_subprocess(settings, monkeypatch):
    for url in (
        "https://localhost",
        "http://external",
        "http://user@localhost",
        "http://localhost?q",
        "http://localhost#x",
        "http://localhost:99999",
    ):
        with pytest.raises(ValueError):
            replace(settings, webview_rpc_url=url)
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_URL", "http://[::1]:9832")
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "desktop-private")
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", "studio-private")
    settings = Settings.from_env()
    assert "private" not in repr(settings) + redact_text("desktop-private studio-private")
    script = (
        "import json,os,sys; r=json.loads(input()); "
        "print(json.dumps({'id':r['id'],'result':{k:v for k,v in os.environ.items() "
        "if k.startswith('ACE_LAB_') and (k.endswith('_TOKEN') or k=='ACE_LAB_URL')}}),flush=True)\n"
        "for line in sys.stdin:\n"
        " r=json.loads(line); env=r['params']['mcpServers'][0]['env']\n"
        " assert {e['name']:e['value'] for e in env} == {k:os.environ[k] for k in "
        "['ACE_LAB_HOME','ACE_LAB_URL','ACE_LAB_PROJECT_ID','ACE_LAB_THREAD_ID']}\n"
        " print(json.dumps({'id':r['id'],'result':{'sessionId':'s'}}),flush=True)"
    )
    acp = ACPClient(
        [sys.executable, "-c", script],
        settings,
        "p",
        "t",
        str(settings.home),
        lambda *_: ("deny", "test"),
        lambda _: None,
    )
    try:
        env = acp.initialize()
        assert env["ACE_LAB_URL"] == "http://127.0.0.1:8788"
        assert not {"ACE_LAB_WEBVIEW_RPC_TOKEN", "ACE_LAB_KATYUSHA_TOKEN"} & env.keys()
        assert acp.session_new() == acp.session_load("s") == "s"
    finally:
        acp.close()


@pytest.mark.parametrize(
    "code",
    [
        "webview_origin_blocked",
        "agent_control_disabled",
        "element_not_found",
        "zero_auto_submit",
        "invalid_url",
        "no_tab",
        "webview_unavailable",
    ],
)
def test_webview_errors(settings, code):
    def handle(req):
        if code == "webview_unavailable":
            raise httpx.ConnectError("desktop-private")
        return httpx.Response(403, json={"error": {"code": code, "message": "desktop-private"}})

    bridge = WebViewBridge(
        replace(
            settings, webview_rpc_url="http://localhost:1234", webview_rpc_token="desktop-private"
        ),
        httpx.MockTransport(handle),
    )
    with pytest.raises(BridgeError) as caught:
        bridge.act("click", tab_id="1", ref="e1")
    assert caught.value.code == code and "desktop-private" not in str(caught.value)


def test_webview_scope_and_permissions(settings, monkeypatch):
    token = "desktop-private"
    settings = replace(settings, webview_rpc_url="http://localhost:9876", webview_rpc_token=token)
    app = create_app(settings)
    state = app.state
    pid = state.workspace.create_project("Relay")["id"]
    critic = state.repo.create_thread(pid, "mock-acp", "critic", persona_id="critic")["id"]
    lead = state.repo.create_thread(pid, "mock-acp", "lead")["id"]
    calls = []

    def handle(req):
        assert req.headers["authorization"] == "Bearer " + token
        body = json.loads(req.content or b"{}")
        calls.append((req.method, req.url.path, body))
        if body.get("id") == "missing":
            return httpx.Response(404, json={"error": {"code": "no_tab", "message": token}})
        return httpx.Response(200, json={"echo": token, "ok": True})

    state.webview = WebViewBridge(settings, httpx.MockTransport(handle))
    url = "/api/v1/webview/agent"
    scope = {"project_id": pid, "thread_id": critic, "op": "list", "params": {}}
    with TestClient(app, client=("192.0.2.12", 1234)) as remote:
        assert remote.post(url, json=scope).status_code == 403
    with TestClient(app, client=("127.0.0.1", 1234)) as client:

        def post(op="list", params=None, **kwargs):
            return client.post(url, json=dict(scope, op=op, params=params or {}, **kwargs))

        assert post(project_id="bad").status_code == 403
        assert post(thread_id="missing").status_code == 404
        assert post("open", {"url": "https://example.org"}).status_code == 403
        assert post("act", {"action": "click"}).status_code == 403
        assert not calls
        assert token not in post().raise_for_status().text
        post("inspect", {"tab_id": "tab"}).raise_for_status()
        assert calls == [("GET", "/tabs", {}), ("POST", "/inspect", {"id": "tab"})]
        error = post("screenshot", {"tab_id": "missing"})
        assert error.status_code == 404 and error.json()["error"]["code"] == "no_tab"
        assert token not in error.text
        scope["thread_id"] = lead
        post("open", {"url": "https://example.org"}).raise_for_status()
        post("act", {"action": "click", "selector": "#next"}).raise_for_status()
        for key in ("selector", "value"):
            denied = post("act", {"action": "click", key: "#submit"})
            assert denied.json()["error"]["code"] == "zero_auto_submit"
        assert state.permissions.check(lead, "shell", "execute")[0] == "deny"
        monkeypatch.setenv("ACE_LAB_THREAD_ID", lead)
        monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
        monkeypatch.delenv("ACE_LAB_URL", raising=False)
        assert dispatch_tool("ace_lab_webview_list", {}, state=state)["ok"]
        monkeypatch.setenv("ACE_LAB_URL", "http://127.0.0.1:8788")
        state.webview = WebViewBridge(replace(settings, webview_rpc_token=None))

        def relay(self, endpoint, **kwargs):
            assert endpoint == os.environ["ACE_LAB_URL"] + url
            assert kwargs["json"] == scope and token not in str(kwargs)
            return httpx.Response(200, json={"ok": True})

        monkeypatch.setattr(httpx.Client, "post", relay)
        assert dispatch_tool("ace_lab_webview_list", {}, state=state)["ok"]


def test_switch_and_handoff(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("Switch")["id"]
    thread = state.supervisor.create_thread(pid, "Switch", task_type="analysis")
    assert thread["effort"] == "high"
    tid = thread["id"]
    url = f"/api/v1/threads/{tid}"
    state.repo.update_thread(tid, status="running", acp_session_id="prior")
    assert client.patch(url + "/model", json={}).json()["error"]["code"] == "thread_busy"
    state.repo.update_thread(tid, status="ready")
    same = client.patch(url + "/model", json={"model_id": "new", "effort": "low"}).json()
    assert same["acp_session_id"] == "prior"
    state.repo.add_message(tid, "user", "old password=hidden")
    state.repo.add_message(tid, "assistant", "answer")
    state.repo.add_message(tid, "assistant", "private thought", "thinking")
    switched = client.patch(url + "/model", json={"agent_id": "mock-acp", "model_id": "mock-high"})
    assert switched.json()["acp_session_id"] is None
    assert state.repo.list_messages(tid)[-1]["kind"] == "handoff"
    assert state.repo.kv_get("thread.handoff." + tid) is True
    prompts = []
    prompt = ACPClient.session_prompt

    def capture(self, text):
        prompts.append(text)
        return prompt(self, text)

    monkeypatch.setattr(ACPClient, "session_prompt", capture)
    for content in ("continue", "again"):
        result = client.post(url + "/messages", json={"content": content}).json()
        assert result["thread"]["status"] == "ready", result
    assert "[Conversation Handoff Summary]" in prompts[0] and "answer" in prompts[0]
    assert "hidden" not in prompts[0] and "private thought" not in prompts[0]
    assert prompts[0].count("continue") == 1
    assert "[Conversation Handoff Summary]" not in prompts[1]
    assert not state.repo.kv_get("thread.handoff." + tid)
    assert state.repo.list_rows("turn_tokens", thread_id=tid)[0]["model"] == "mock-high"
