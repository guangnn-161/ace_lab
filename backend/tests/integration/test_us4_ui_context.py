from ace_lab.mcp_server.server import dispatch_tool


def test_ui_relay_round_trip_and_isolation(client, monkeypatch):
    state = client.app.state
    pid, other = [state.workspace.create_project(name)["id"] for name in ("First", "Second")]
    tid = state.repo.create_thread(pid, "mock-acp", "Research", access="read_write")["id"]
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    base = "/api/v1/ui-context/"
    url = base + pid
    empty = {"view": None, "cmd": None, "ack": None}
    assert client.get(url).json() == empty
    view = {
        "route": "dashboards",
        "active_tab": "dashboards",
        "selected_item_id": None,
        "visible_dashboard": "alpha",
    }
    client.put(url + "/view", json={"route": "workspace"}).raise_for_status()
    client.put(url + "/view", json=view).raise_for_status()
    assert dispatch_tool("ace_lab_ui_view", {}) == {"view": view}
    args = {"action": "navigate", "target": "gates", "payload": {"selected_item_id": "a"}}
    with client.websocket_connect("/ws/events") as ws:
        # Use the stdio dispatcher's own services and SQLite relay.
        result = dispatch_tool("ace_lab_ui_cmd", args)
        assert result["status"] == "queued"
        event = ws.receive_json()
        assert event["event"] == "ui.cmd" and event["at"]
        assert event["project_id"] == pid and event["thread_id"] == tid
        command = {**result, **args}
        assert event["data"] == command
        ack = {"command_id": result["command_id"], "status": "applied"}
        assert client.post(base + other + "/ack", json=ack).status_code == 409
        client.post(url + "/ack", json=ack).raise_for_status()
        received = ws.receive_json()
        assert received["event"] == "ui.ack" and received["data"] == ack
    assert client.get(url).json() == {"view": view, "cmd": command, "ack": ack}
    assert client.get(base + other).json() == empty
    client.put(base + other + "/view", json={"route": "notes"}).raise_for_status()
    assert dispatch_tool("ace_lab_ui_view", {}) == {"view": view}


def test_health_remembers_last_project(client, tmp_path):
    repo = client.app.state.repo
    project_ids = [repo.create_project(name, tmp_path / name)["id"] for name in ("First", "Second")]
    health_url = "/api/v1/healthz"
    assert client.get(health_url).raise_for_status().json()["last_project_id"] is None

    for pid in project_ids:
        client.put(f"/api/v1/ui-context/{pid}/view", json={"route": "overview"}).raise_for_status()
        assert client.get(health_url).raise_for_status().json()["last_project_id"] == pid


def test_ui_unknown_project(client):
    url = "/api/v1/ui-context/missing"
    assert client.get(url).status_code == 404
    assert client.put(url + "/view", json={"route": "workspace"}).status_code == 404
    ack = {"command_id": "missing", "status": "rejected"}
    assert client.post(url + "/ack", json=ack).status_code == 404
