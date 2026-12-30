import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def project(client, sample_project):
    state = client.app.state
    row = state.workspace.create_project("Test", workspace_path=sample_project)
    return state, row["id"], sample_project


def test_layout_and_note_paths(client, settings):
    manager = client.app.state.workspace
    project = manager.create_project("../Test : Research")
    root = Path(project["workspace_path"])
    pid = project["id"]
    assert root.parent == settings.home / "projects"
    assert all(
        (root / p).is_dir()
        for p in (
            "notes",
            "scripts",
            "work",
            "config/dashboards",
            ".ace-lab/config",
            ".ace-lab/state",
        )
    )
    assert json.loads((root / ".ace-lab/project.json").read_text()) == {
        key: project[key] for key in ("id", "name", "research_type", "schema_version")
    }
    for slug in ("", "../x", r"..\outside", "a/b", "x:stream", ".env", "CON", "a.md"):
        with pytest.raises(ValueError):
            manager.write_note(pid, slug, "blocked")
        with pytest.raises(ValueError):
            manager.read_note(pid, slug)
    with pytest.raises(ValueError):
        manager.create_project("duplicate", workspace_path=root)
    with pytest.raises(ValueError):
        manager.create_project("overlap", workspace_path=settings.home / "data/checkpoints")
    assert client.get(f"/api/v1/projects/{pid}/notes/missing").status_code == 404


def test_empty_snapshots_and_project_isolation(project, settings):
    state, pid, root = project
    other = state.repo.create_project("empty", root.parent / "empty")
    empty = Path(other["workspace_path"])
    empty.mkdir()
    cp = state.checkpoints
    target = cp.create_snapshot(other["id"], empty)
    assert target["git_ref"] == f"refs/ace-lab/{target['id']}"
    bare = settings.home / "data/checkpoints" / f"{other['id']}.git"
    assert (bare / target["git_ref"]).read_text().strip() == target["commit_sha"]
    assert (bare / "ace-lab.index").exists()
    (empty / "extra").write_text("new")
    (empty / ".env.local").write_text("preserve")
    cp.rollback(other["id"], empty, target["id"])
    assert {p.name for p in empty.iterdir()} == {".env.local"}
    assert not (root / ".git").exists()
    with pytest.raises(KeyError):
        cp.rollback(pid, root, target["id"])


def test_existing_git_metadata_stays_private(project):
    state, pid, root = project
    metadata = root / ".git"
    metadata.mkdir()
    index = metadata / "index"
    index.write_bytes(b"user index")
    state.workspace.write_note(pid, "overview", "one")
    snapshot = state.checkpoints.create_snapshot(pid, root)
    index.write_bytes(b"updated user index")
    state.workspace.write_note(pid, "overview", "two")
    result = state.checkpoints.rollback(pid, root, snapshot["id"])
    assert index.read_bytes() == b"updated user index"
    assert {p.name for p in metadata.iterdir()} == {"index"}
    assert result["changed_files"] == ["notes/overview.md"]


def test_watch_registry_and_dashboard_errors(project):
    state, pid, root = project
    config = root / ".ace-lab/config"
    assert state.watches.list_watches(pid) == []
    registry = config / "watches.toml"
    for field in (
        'id="UPPER"',
        'script="scripts/../x"',
        'script="work/file"',
        "timeout_seconds=301",
        "timeout_seconds=true",
        "paused=0",
        'schedule="fast"',
    ):
        fields = {"id": 'id="ok"', "script": 'script="scripts/a.py"'}
        fields[field.split("=")[0]] = field
        registry.write_text("[[watch]]\n" + "\n".join(fields.values()))
        with pytest.raises(ValueError):
            state.watches.list_watches(pid)
    (config / "dashboards/broken.toml").write_text("not toml")
    (config / "dashboards/test.toml").write_text(
        '[[blocks]]\nkind="embed"\npath="../outside"\nwidth=2\n'
        '[[blocks]]\nkind="table"\nwatch="missing"\npart="rows"\nwidth=12\n'
        '[[blocks]]\nkind="bad"\nwidth=4\n'
        '[[blocks]]\nkind="bars"\nwidth=true\n'
        '[[blocks]]\nkind="suggest"\nhint="continue"\nwidth=1\n'
    )
    broken, dashboard = state.dashboards.list_dashboards(pid)
    assert broken["error"]
    assert all(b["error"] for b in dashboard["blocks"][:4])
    assert dashboard["blocks"][4]["hint"] == "continue"


def test_strict_watch_output(project):
    state, pid, root = project
    (root / "config/watches.toml").write_text('[[watch]]\nid="one"\nscript="scripts/a.py"')
    payload = {"status": "ok", "as_of": "2026-12-29", "source": "local", "cards": {}}
    for raw in (
        b"\xff",
        b"{}{}",
        b"[]",
        b"{}",
        json.dumps(payload | {"cards": []}).encode(),
        json.dumps(payload | {"status": "invalid"}).encode(),
        json.dumps(payload | {"as_of": "2026-12-29T08:00+00:99"}).encode(),
        json.dumps(payload | {"cards": {"value": float("nan")}}).encode(),
    ):
        (root / "scripts/a.py").write_text(f"import sys\nsys.stdout.buffer.write({raw!r})")
        assert state.watches.run_watch(pid, "one")["status"] == "error"
    assert state.watches.latest_ok_state(pid, "one") is None


def test_schedule_boundaries(project):
    state, pid, root = project
    (root / ".ace-lab/config/watches.toml").write_text(
        "".join(
            f'[[watch]]\nid="{name}"\nscript="scripts/a.py"\nschedule="{schedule}"\npaused={paused}\n'
            for name, schedule, paused in (
                ("m", "manual", "false"),
                ("p", "hourly", "true"),
                ("h", "hourly", "false"),
                ("d", "daily", "false"),
                ("c", "after-close", "false"),
            )
        )
    )
    (root / "scripts/a.py").write_text(
        """print('{"status":"ok","source":"test","as_of":"2026-12-25","cards":{}}')"""
    )
    friday = datetime(2026, 12, 25, 8, 4, tzinfo=UTC)
    tick = state.watches.tick
    assert tick(now=friday)["executed"] == ["h", "d"]
    assert tick(pid, friday + timedelta(minutes=1))["executed"] == ["c"]
    assert not tick(pid, friday + timedelta(seconds=3599))["executed"]
    assert tick(pid, friday + timedelta(hours=1))["executed"] == ["h"]
    assert tick(pid, friday + timedelta(days=1))["executed"] == ["h", "d"]
    assert tick(pid, friday + timedelta(days=3, minutes=2))["executed"] == ["h", "d", "c"]


def test_export_scoping_and_nested_secrets(project):
    state, pid, root = project
    state.repo.create_pending_write(pid, "me", "note", "test", {"token": "private-value"}, "x")
    state.repo.create_project("unrelated-project", root.parent / "other")
    (root / "work/auth.json").write_text("private-value")
    (root / "scripts/example.py").write_text('api_key = "private-value"')
    (root / "work/utf16.txt").write_bytes("password=private-value".encode("utf-16-le"))
    (root / "work/.env.d").mkdir()
    (root / "work/.env.d/config").write_text("private-value")
    state.repo.kv_set(f"dash.draft.{pid}.one", {"api_key": "private-value"})
    state.repo.kv_set("ui.cmd.unrelated", "unrelated-project")
    report = state.exporter.export_project(pid)
    with ZipFile(report["archive_path"]) as archive:
        assert "work/auth.json" not in archive.namelist()
        assert "work/.env.d/config" not in archive.namelist()
        assert json.loads(archive.read("lab-data.json"))["kv"]
        for name in archive.namelist():
            content = archive.read(name)
            assert b"private-value" not in content.replace(b"\0", b"")
            assert b"unrelated-project" not in content
