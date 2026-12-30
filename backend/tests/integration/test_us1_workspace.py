import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

BASE = "/api/v1/projects"


def test_us1_workspace(client, settings, fake_secrets):
    response = client.post(BASE, json={"name": "Signal review", "research_type": "alpha"})
    assert response.status_code == 201
    project = response.json()
    pid = project["id"]
    url = f"{BASE}/{pid}"
    root = Path(project["workspace_path"])
    state = client.app.state
    assert client.get(BASE).json() == [project]
    assert client.get(url).json()["id"] == pid
    assert client.get(f"{BASE}/missing/notes").status_code == 404

    state.workspace.write_note(pid, "overview", "original")
    before = state.checkpoints.create_snapshot(pid, root, "before")
    state.workspace.write_note(pid, "overview", "changed")
    state.checkpoints.create_snapshot(pid, root, "after")
    assert client.post(f"{url}/snapshots").json()["phase"] == "manual"
    assert client.get(f"{url}/notes").json()[0]["slug"] == "overview"
    (root / "notes/overview.md").write_text("external", encoding="utf-8")
    added = root / "work/new.txt"
    added.write_text("new")
    ignored = root / ".ace-lab/state/local"
    ignored.write_text("keep")
    start = time.perf_counter()
    result = client.post(f"{url}/snapshots/{before['id']}/rollback").raise_for_status().json()
    assert time.perf_counter() - start < 2
    assert result["restored_snapshot_id"] == before["id"]
    assert set(result["changed_files"]) == {"notes/overview.md", "work/new.txt"}
    assert not added.exists() and ignored.read_text() == "keep"
    assert client.get(f"{url}/notes/overview").json()["content"] == "original"
    safety = client.get(f"{url}/snapshots").json()[0]
    assert safety["phase"] == "pre_rollback" and safety["id"] == result["safety_snapshot_id"]
    state.checkpoints.rollback(pid, root, safety["id"])
    assert added.read_text() == "new" and state.workspace.read_note(pid, "overview") == "external"

    config = root / ".ace-lab/config"
    (config / "watches.toml").write_text(
        '[[watch]]\nid="metrics"\nscript="scripts/watch.py"\ntimeout_seconds=1\nschedule="hourly"'
    )
    script = root / "scripts/watch.py"
    cards = {"count": {"value": 3}, "bars": [{"value": 3}], "table": {"rows": [[3]]}}
    payload = {"status": "ok", "as_of": "2026-12-29", "source": "local", "cards": cards}
    good = f"import sys\nprint('log', file=sys.stderr)\nprint({json.dumps(payload)!r})"
    script.write_text(good)
    run = f"{url}/watches/metrics/run"
    with client.websocket_connect("/ws/events") as socket:
        valid = client.post(run).raise_for_status().json()
        assert valid["status"] == "ok"
        event = socket.receive_json()
        assert event["event"] == "watch.updated" and event["project_id"] == pid
    for code, status in [
        ("print('noise')\n" + good, "error"),
        ("import sys\nsys.exit('password=hunter2')", "error"),
        ("import time\ntime.sleep(5)", "timeout"),
    ]:
        script.write_text(code)
        failure = client.post(run).raise_for_status().json()
        assert failure["status"] == status and "hunter2" not in failure["error_message"]
        assert state.watches.latest_ok_state(pid, "metrics")["id"] == valid["id"]
    assert client.get(f"{url}/watches").json()[0]["latest_state"]["status"] == "timeout"
    assert client.post(f"{url}/watches/tick").json()["executed"] == []

    blocks = [
        ("figure", 'watch="metrics"\npart="count"'),
        ("bars", 'watch="metrics"\npart="bars"'),
        ("table", 'watch="metrics"\npart="table"'),
        ("note", 'note="overview"'),
        ("embed", 'path="work/report.html"'),
        ("suggest", 'hint="Review"'),
    ]
    (config / "dashboards/overview.toml").write_text(
        'title="Overview"\n'
        + "".join(
            f'[[blocks]]\nid="{kind}"\nkind="{kind}"\nwidth=6\n{fields}\n'
            for kind, fields in blocks
        )
    )
    resolved = client.get(f"{url}/dashboards").json()[0]["blocks"]
    assert [block["data"] for block in resolved[:4]] == [*cards.values(), "external"]
    assert resolved[4]["path"] == "work/report.html" and resolved[5]["hint"] == "Review"
    script.write_text(good)
    now = datetime.fromisoformat(failure["ran_at"])
    assert state.watches.tick(pid, now + timedelta(hours=1))["executed"] == ["metrics"]

    state.workspace.write_note(pid, "private", "\n".join(fake_secrets))
    (root / "work/.env").write_text("do-not-export")
    (root / "work/data.json").write_text('{"token":"do-not-export","ok":true}')
    thread = state.repo.create_thread(pid, "mock", "password=hunter2")
    state.repo.add_message(thread["id"], "user", "secret=hidden")
    item = state.repo.create_research_item(pid, "idea", "Metrics", "token=fake_token", "me")
    state.repo.record_gate_run(pid, item["id"], "data_integrity", True, [], "verified")
    report = client.post(f"{url}/export").raise_for_status().json()
    assert report["scrubbed_patterns_count"] >= len(fake_secrets)
    assert "work/.env" in report["excluded_files"]
    assert Path(report["archive_path"]).parent == settings.home / "exports"
    with ZipFile(report["archive_path"]) as archive:
        assert {
            "HANDOFF.md",
            "lab-data.json",
            ".ace-lab/project.json",
            "scripts/watch.py",
            "notes/private.md",
            "work/data.json",
        } <= set(archive.namelist())
        assert "work/.env" not in archive.namelist()
        assert json.loads(archive.read("work/data.json"))["ok"]
        assert json.loads(archive.read("lab-data.json"))["thread_messages"]
        assert b"data_integrity" in archive.read("HANDOFF.md")
        contents = b"\n".join(archive.read(name) for name in archive.namelist())
        for secret in [*fake_secrets, "do-not-export"]:
            assert secret.split("=")[-1].split()[-1].encode() not in contents
