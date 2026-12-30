import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from ace_lab.api.app import create_app
from fastapi.testclient import TestClient

BASE = "/api/v1"


@pytest.fixture
def lab(settings, tmp_path):
    config = shutil.copytree(settings.config_dir, tmp_path / "config")
    with TestClient(create_app(replace(settings, config_dir=config))) as client:
        patch = {
            "tasks": {"analysis": {"agent": "mock-acp"}},
            "orchestration": {"roles": {"worker": "mock-acp", "lead": "mock-acp"}},
            "adapters": {"offline": {"command": "ace-lab-nonexistent-adapter", "args": []}},
        }
        client.put(f"{BASE}/routing", json=patch).raise_for_status()
        project = client.post(f"{BASE}/projects", json={"name": "US2"}).raise_for_status().json()
        yield client, f"{BASE}/projects/{project['id']}", Path(project["workspace_path"])


def create(client, project, **kwargs):
    body = {"title": "Analysis", **kwargs}
    response = client.post(f"{project}/threads", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_registered_project_can_retry_failed_skill_sync(client, sample_project):
    config = sample_project / ".ace-lab/project.toml"
    config.write_text('enabled_extensions = ["missing"]')
    response = client.post(
        f"{BASE}/projects", json={"name": "Existing", "workspace_path": str(sample_project)}
    )
    assert response.status_code == 201 and response.headers["X-ACE-Lab-Skills"] == "sync-failed"
    sync = f"{BASE}/projects/{response.json()['id']}/skills/sync"
    assert client.post(sync).status_code == 400
    config.write_text('enabled_extensions = ["ace-gate-reviewer"]')
    assert client.post(sync).json()["synced"] == ["ace-gate-reviewer"]


def test_turn_resume_snapshots_and_telemetry(lab):
    client, project, root = lab
    assert client.get(f"{BASE}/routing").json()["tasks"]["analysis"]["agent"] == "mock-acp"
    assert any(p["id"] == "critic" for p in client.get(f"{BASE}/personas").json())
    for skill in client.get(f"{BASE}/skills").json():
        for target in [".agents", ".claude"]:
            assert (root / target / "skills" / skill["id"] / "SKILL.md").is_file()
    client.post(f"{project}/skills/sync").raise_for_status()
    thread = create(client, project, task_type="analysis", persona_id="analyst")
    assert thread["agent_id"] == "mock-acp"
    url = f"{BASE}/threads/{thread['id']}"
    with client.websocket_connect("/ws/events") as socket:
        body = {"content": "[mock:usage] [mock:split:2] [mock:mcp:propose_note] password=hidden"}
        client.post(f"{url}/messages", json=body).raise_for_status()
        events = [socket.receive_json()]
        assert events[0]["data"]["status"] == "running"
        while events[-1]["event"] != "thread.status" or len(events) == 1:
            events.append(socket.receive_json())
        assert events[-1]["data"]["status"] == "ready"
        assert any(e["event"] == "thread.delta" for e in events)
        assert all(e["thread_id"] == thread["id"] for e in events)
        assert "hidden" not in str(events)
    messages = client.get(f"{url}/messages").json()
    assert messages[0]["role"] == "user" and "hidden" not in str(messages)
    assert {"thinking", "text", "tool_call"} <= {m["kind"] for m in messages}
    snapshots = client.get(f"{project}/snapshots").json()
    assert [s["phase"] for s in snapshots] == ["after", "before"]
    assert all(s["message_id"] == messages[0]["id"] for s in snapshots)
    data = client.get(f"{url}/telemetry").json()
    assert {c["tool_name"] for c in data["tool_calls"]} == {"ace_lab_split", "ace_lab_propose_note"}
    for call in data["tool_calls"]:
        assert len(call["args_hash"]) == 64 and call["payload_bytes"] > 0
        assert call["duration_ms"] >= 0 and not call["truncated"]
    (tokens,) = data["turn_tokens"]
    for key in [
        "input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "thought_tokens",
    ]:
        assert tokens[key] > 0
    session = client.get(f"{project}/threads").json()[0]["acp_session_id"]
    client.post(f"{url}/messages", json={"content": "continue"}).raise_for_status()
    resumed = client.get(f"{project}/threads").json()[0]
    assert session and resumed["acp_session_id"] == session
    assert resumed["persona_id"] == "analyst"
    reply = client.get(f"{url}/messages").json()[-1]
    assert reply["role"] == "assistant" and "continue" in reply["content"]
    assert "persona=analyst" not in reply["content"]


def test_read_only_cannot_be_overridden(lab):
    client, project, _ = lab
    client.app.state.supervisor.permission_handler = lambda *_: ("allow", "user")
    thread = create(
        client, project, agent_id="mock-acp", persona_id="critic", requested_access="read_write"
    )
    assert thread["access"] == "read"
    url = f"{BASE}/threads/{thread['id']}"
    client.post(f"{url}/messages", json={"content": "[mock:write_attempt]"}).raise_for_status()
    assert "deny" in client.get(f"{url}/messages").json()[-1]["content"]
    telemetry = client.get(f"{url}/telemetry").json()
    (entry,) = telemetry["permission_log"]
    assert (entry["decision"], entry["policy_source"]) == ("deny", "access:read")
    assert telemetry["tool_calls"][0]["outcome"] == "denied"
    assert not client.get(f"{project}/snapshots").json()
    response = client.post(f"{url}/split", json={"mode": "parallel", "parts": []})
    assert response.status_code == 403 and response.json()["error"]["code"] == "access_denied"


@pytest.mark.parametrize("mode", ["parallel", "sequential"])
def test_split_and_verify(lab, mode):
    client, project, _ = lab
    grant = {"max_workers": 2, "allowed_agents": ["mock-acp"], "verifier_agent_id": "mock-acp"}
    parent = create(client, project, split_grant=grant)
    url = f"{BASE}/threads/{parent['id']}/split"
    parts = [{"title": f"Part {n}", "brief": f"check {n}"} for n in range(2)]
    response = client.post(url, json={"mode": mode, "parts": parts * 2})
    assert (
        response.status_code == 400 and response.json()["error"]["code"] == "split_limit_exceeded"
    )
    assert (
        client.post(
            url, json={"mode": mode, "parts": parts, "verifier_agent_id": "offline"}
        ).status_code
        == 403
    )
    assert len(client.get(f"{project}/threads").json()) == 1
    run = client.post(url, json={"mode": mode, "parts": parts}).raise_for_status().json()
    assert run["state"] == "done" and run["completed_at"]
    summaries = json.loads(run["parts_json"])
    assert len(summaries) == 2 and all(p["summary"] and p["state"] == "done" for p in summaries)
    assert summaries[0]["verifier_summary"]
    children = [
        t for t in client.get(f"{project}/threads").json() if t["parent_thread_id"] == parent["id"]
    ]
    assert len(children) == 3
    (critic,) = [t for t in children if t["persona_id"] == "critic"]
    assert critic["access"] == "read" and critic["status"] == "ready"
    prompt = client.get(f"{BASE}/threads/{critic['id']}/messages").json()[0]["content"]
    assert all(part["summary"] in prompt for part in summaries)


def test_invalid_grant_and_unavailable_adapter(lab):
    client, project, _ = lab
    invalid = {"title": "bad", "split_grant": {"max_workers": 9}}
    assert client.post(f"{project}/threads", json=invalid).status_code in {400, 422}
    assert not client.get(f"{project}/threads").json()
    thread = create(client, project, agent_id="offline")
    url = f"{BASE}/threads/{thread['id']}"
    client.post(f"{url}/messages", json={"content": "hello"})
    (result,) = client.get(f"{project}/threads").json()
    assert result["status"] == "error" and "unavailable" in result["last_error"].lower()


def test_cancel_during_permission_and_resume(lab):
    client, project, _ = lab
    thread = create(client, project, agent_id="mock-acp")
    url = f"{BASE}/threads/{thread['id']}"
    requested, release = Event(), Event()

    def permission(name, kind, args):
        assert (name, kind, args["path"]) == ("write_file", "edit", "notes/mock.md")
        requested.set()
        assert release.wait(10)
        return "allow", "user"

    client.app.state.supervisor.permission_handler = permission
    body = {"content": "[mock:write_attempt]"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(client.post, f"{url}/messages", json=body)
        try:
            assert requested.wait(10)
            assert (
                client.post(f"{url}/messages", json=body).json()["error"]["code"] == "thread_busy"
            )
            assert client.post(f"{url}/cancel").json()["status"] == "stopped"
        finally:
            release.set()
        assert turn.result(timeout=10).json()["thread"]["status"] == "stopped"
    assert client.get(f"{url}/telemetry").json()["permission_log"][-1]["decision"] == "deny"
    resumed = client.post(f"{url}/messages", json=body).raise_for_status().json()
    assert resumed["thread"]["status"] == "ready"
    assert "allow" in resumed["message"]["content"]
    assert client.get(f"{url}/telemetry").json()["permission_log"][-1]["policy_source"] == "user"


def test_split_rejects_invalid_worker_before_dispatch_and_records_failure(lab):
    client, project, _ = lab
    parent = create(client, project, split_grant={"allowed_agents": ["offline"]})
    url = f"{BASE}/threads/{parent['id']}/split"
    part = {"title": "Review", "brief": "check evidence"}
    body = {"mode": "parallel", "parts": [part]}
    assert client.post(url, json=body).status_code == 403
    assert len(client.get(f"{project}/threads").json()) == 1
    part["agent_id"] = "offline"
    result = client.post(url, json=body).raise_for_status().json()
    assert result["state"] == "failed" and result["completed_at"]
    assert json.loads(result["parts_json"])[0]["state"] == "failed"
