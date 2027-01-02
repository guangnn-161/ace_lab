"""Exercise discovery and activation without changing the installed catalog."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from ace_lab.orchestrator.acp_client import ACPClient
from ace_lab.orchestrator.skills import SkillExtension

BASE = "/api/v1"
REF = "references/deep/example.md"


def install(directory, key, **metadata):
    folder = directory / key
    folder.mkdir(parents=True, exist_ok=True)
    header = {"name": key.title(), "description": "Compare two observations.", **metadata}
    (folder / "SKILL.md").write_text(
        "---\n" + yaml.safe_dump(header) + "---\nBrief introduction.\n", encoding="utf-8"
    )
    (folder / header.get("playbook_path", "playbook.md")).write_text("MANUAL BODY")
    return folder


@pytest.fixture
def catalog(client, tmp_path):
    service = client.app.state.skills
    service.directory = tmp_path / "config/extensions"
    folder = install(
        service.directory,
        "zeta",
        id="spoof",
        playbook_path="guide.md",
        tags=[" test "],
        recommended_personas=["critic"],
        references=["root.md", REF],
    )
    (folder / REF).parent.mkdir(parents=True)
    (folder / REF).write_bytes("## Other\r\n# Résumé\r\nREFERENCE BODY".encode())
    (folder / "root.md").write_text("No heading")
    (folder / "private.md").write_text("Undeclared")
    install(service.directory, "legacy")
    return service


@pytest.fixture
def pair(catalog):
    return [catalog.workspace.create_project(name)["id"] for name in ("A", "B")]


def test_catalog_and_detail(catalog):
    legacy, custom = catalog.list_skills()
    assert legacy == {
        "id": "legacy",
        "name": "Legacy",
        "description": "Compare two observations.",
        "category": "research",
        "version": "1.0.0",
        "playbook_path": "playbook.md",
        "tags": [],
        "recommended_personas": [],
        "references": [],
    }
    assert custom["id"] == "zeta" and custom["tags"] == ["test"]
    assert catalog.load_skill("Zeta", "guide.md") == catalog.load_playbook("Zeta") == "MANUAL BODY"
    detail = catalog.get_skill_detail("zeta")
    assert detail == {
        **custom,
        "skill_md": catalog.load_skill("zeta"),
        "playbook_md": "MANUAL BODY",
        "references": [
            {"path": "root.md", "title": "root", "bytes": 10},
            {
                "path": REF,
                "title": "Résumé",
                "bytes": (catalog.directory / "zeta" / REF).stat().st_size,
            },
        ],
    }
    assert catalog.load_component("zeta", REF).endswith("REFERENCE BODY")


@pytest.mark.parametrize(
    "bad",
    [
        {"category": "other"},
        {"version": "v1.0.0"},
        {"version": "1.0.0-dev"},
        {"version": 1},
        {"tags": ["x", " x "]},
        {"tags": ["x" * 41]},
        {"tags": list("abcdefghijklm")},
        {"recommended_personas": ["lead"]},
        {"id": "A"},
        {"id": "a" * 65},
        {"name": " "},
        {"name": "a" * 81},
        {"description": "a" * 401},
    ],
)
def test_boundaries(bad):
    values = {"id": "a" * 64, "name": "a" * 80, "description": "a" * 400, "tags": ["a" * 40]}
    SkillExtension(**values)
    with pytest.raises(ValueError):
        SkillExtension(**(values | bad))


@pytest.mark.parametrize(
    "component",
    [
        "../legacy/SKILL.md",
        r"..\legacy\SKILL.md",
        "C:bad.md",
        "C:/bad.md",
        "/bad.md",
        "private.md",
        "root.md:stream.md",
        "file.txt",
        "./root.md",
        "root.md\0",
        "references//deep/example.md",
    ],
)
def test_confined_components(catalog, component):
    with pytest.raises(ValueError):
        catalog.load_skill("Zeta", component)


@pytest.mark.parametrize(
    "reference", ["absent.md", "private/file.md", "bad.txt", "../legacy/SKILL.md"]
)
def test_bad_reference(catalog, reference):
    install(catalog.directory, "bad", references=[reference])
    with pytest.raises((ValueError, FileNotFoundError)):
        catalog.list_skills()


@pytest.mark.parametrize("content", [b"\xff", b"  \r\n"])
def test_unreadable_reference(catalog, content):
    (catalog.directory / "zeta/root.md").write_bytes(content)
    with pytest.raises(ValueError):
        catalog.list_skills()


@pytest.mark.parametrize(
    "junction",
    [False, pytest.param(True, marks=pytest.mark.skipif(os.name != "nt", reason="NTFS junctions"))],
)
def test_redirect_after_discovery(catalog, tmp_path, junction):
    catalog.list_skills()
    refs = catalog.directory / "zeta/references"
    outside = tmp_path / "outside"
    refs.rename(outside)
    if junction:
        import _winapi

        _winapi.CreateJunction(str(outside), str(refs))
    else:
        try:
            refs.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        catalog.load_component("zeta", REF)


def stubs(root, key="legacy"):
    return [root / tree / "skills" / key / "SKILL.md" for tree in (".agents", ".claude")]


def test_project_isolation_and_restore(catalog, pair):
    a, b = pair
    root = catalog.workspace.root(a)
    assert catalog.sync_project_skills(a) == ["legacy", "zeta"]
    assert catalog.set_project_skills(a, ["zeta"]) == ["zeta"]
    assert catalog.set_project_skills(a, []) == catalog.sync_project_skills(a) == []
    for path in stubs(root):
        assert not path.exists() and path.with_suffix(".md.disabled").exists()
    assert catalog.set_project_skills(a, ["zeta", "legacy"]) == ["zeta", "legacy"]
    for path in stubs(root):
        assert (
            "ace_lab_playbook" in path.read_text() and not path.with_suffix(".md.disabled").exists()
        )
    assert catalog.get_project_skills(b)["enabled_extensions"] == ["legacy", "zeta"]
    assert not (catalog.workspace.root(b) / ".agents").exists()


def test_ownership_and_preflight(catalog, pair):
    a, _ = pair
    catalog.sync_project_skills(a)
    active, other = stubs(catalog.workspace.root(a))
    active.write_text("personal")
    collision = other.with_suffix(".md.disabled")
    collision.write_text("personal backup")
    assert catalog.sync_project_skills(a) == ["legacy", "zeta"]
    assert active.read_text() == "personal" and collision.read_text() == "personal backup"
    (catalog.workspace.root(a) / ".ace-lab/project.toml").write_text("enabled_extensions = []")
    with pytest.raises(ValueError):
        catalog.sync_project_skills(a)
    assert other.exists() and collision.read_text() == "personal backup"


def test_toml_patch_and_repair(catalog, pair, monkeypatch):
    a, _ = pair
    config = catalog.workspace.root(a) / ".ace-lab/project.toml"
    before = '''# intact
memo = """
enabled_extensions = ["example"]
"""
"enabled_extensions" = [
  "gone", # ]
] # choice
[other]
enabled_extensions = ["nested"]
'''
    config.write_text(before)
    with pytest.raises(ValueError):
        catalog.get_project_skills(a)
    for ids in [["legacy", "legacy"], ["bad"], [1], "legacy"]:
        with pytest.raises(ValueError):
            catalog.set_project_skills(a, ids)
        assert config.read_text() == before
    catalog.set_project_skills(a, ["zeta"])
    after = config.read_text()
    assert "# ]" in after
    assert after.startswith(before.split('"enabled_extensions"')[0])
    assert after.endswith(before[before.index(" # choice") :])
    assert tomllib.loads(after) == tomllib.loads(before) | {"enabled_extensions": ["zeta"]}

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        catalog.set_project_skills(a, [])
    assert config.read_text() == after


def test_root_insertion_and_invalid_configuration(catalog, pair):
    a, _ = pair
    config = catalog.workspace.root(a) / ".ace-lab/project.toml"
    original = b"# keep\r\n[personal]\r\nenabled_extensions = ['private']\r\n"
    config.write_bytes(original)
    catalog.set_project_skills(a, [])
    assert config.read_bytes() == b"enabled_extensions = []\r\n" + original
    config.write_text("enabled_extensions = [")
    with pytest.raises(ValueError):
        catalog.set_project_skills(a, [])
    assert config.read_text() == "enabled_extensions = ["


def test_preflight_both_trees(catalog, pair):
    root = catalog.workspace.root(pair[0])
    (root / ".claude").write_text("occupied")
    with pytest.raises(ValueError):
        catalog.sync_project_skills(pair[0])
    assert not (root / ".agents").exists()


def test_concurrent_selections_are_serialized(catalog, pair):
    from concurrent.futures import ThreadPoolExecutor

    a, _ = pair
    choices = [["legacy"], ["zeta"], [], ["zeta", "legacy"]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda ids: catalog.set_project_skills(a, ids), choices))
    assert results == choices
    selected = catalog.get_project_skills(a)["enabled_extensions"]
    for key in ("legacy", "zeta"):
        for path in stubs(catalog.workspace.root(a), key):
            assert path.exists() == (key in selected)
            assert path.with_suffix(".md.disabled").exists() == (key not in selected)


def test_personal_disabled_copy_and_preflight_conflict(client, catalog, pair):
    a, _ = pair
    root = catalog.workspace.root(a)
    disabled = stubs(root, "zeta")[1].with_suffix(".md.disabled")
    disabled.parent.mkdir(parents=True)
    disabled.write_bytes(b"personal backup")
    catalog.sync_project_skills(a)
    url = f"{BASE}/projects/{a}/skills"
    response = client.put(url, json={"enabled_extensions": []})
    assert response.status_code == 500 and response.json()["error"]["code"] == "skills_sync_failed"
    assert client.get(url).json()["enabled_extensions"] == []
    assert all(path.exists() for path in stubs(root) + stubs(root, "zeta"))
    assert client.post(url + "/sync").status_code == 400
    assert disabled.read_bytes() == b"personal backup"
    disabled.rename(disabled.with_name("personal-backup"))
    assert client.post(url + "/sync").json() == {"synced": []}
    assert all(not path.exists() for path in stubs(root) + stubs(root, "zeta"))


@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")
@pytest.mark.parametrize("target", [".ace-lab", ".claude", "zeta"])
def test_redirected_directories(catalog, pair, tmp_path, target):
    import _winapi

    root = catalog.workspace.root(pair[0])
    directory = (catalog.directory if target == "zeta" else root) / target
    outside = tmp_path / "redirected"
    if directory.exists():
        directory.rename(outside)
    else:
        outside.mkdir()
    _winapi.CreateJunction(str(outside), str(directory))
    with pytest.raises(ValueError):
        catalog.sync_project_skills(pair[0])
    assert not (root / ".agents").exists()
    assert not (outside / "skills").exists()


def test_oversized_entry_does_not_hide_shorter_entries(catalog, pair):
    from ace_lab.orchestrator.skills import PROMPT_INDEX_MAX_CHARS

    folder = install(catalog.directory, "aaa", references=[f"example-{i}.md" for i in range(320)])
    for i in range(320):
        (folder / f"example-{i}.md").write_text("Example")
    index = catalog.prompt_skill_index(pair[0])
    assert (
        "aaa" not in index
        and "legacy" in index
        and "omitted" in index
        and len(index) <= PROMPT_INDEX_MAX_CHARS
    )


def test_sync_status_and_ensure_synced(catalog, pair):
    a, _ = pair
    before = catalog.skill_sync_status(a)
    assert before == {
        "total_catalog": 2,
        "enabled_count": 2,
        "synced_disk_count": 0,
        "sync_drift": True,
    }
    assert not (catalog.workspace.root(a) / ".agents").exists()
    assert catalog.ensure_project_skills_synced(a) is True
    after = catalog.skill_sync_status(a)
    assert after == {
        "total_catalog": 2,
        "enabled_count": 2,
        "synced_disk_count": 2,
        "sync_drift": False,
    }
    assert catalog.ensure_project_skills_synced(a) is False


def test_http(client, catalog, pair, monkeypatch):
    a, _ = pair
    url = f"{BASE}/projects/{a}/skills"
    global_url = BASE + "/skills"
    assert client.get(global_url).json() == catalog.list_skills()
    assert client.get(global_url + "/zeta").json() == catalog.get_skill_detail("zeta")
    comp = global_url + "/zeta/component"
    assert client.get(comp + "?path=references%2Fdeep%2Fexample.md").json() == {
        "path": REF,
        "content": catalog.load_component("zeta", REF),
    }
    assert client.get(comp).status_code == 422
    assert client.get(comp, params={"path": "private.md"}).status_code == 400
    assert client.get(comp + "?path=references%252Fdeep%252Fexample.md").status_code == 400
    assert client.get(global_url + "/Zeta").status_code == 400
    assert client.get(global_url + "/missing").status_code == 404
    assert client.get(BASE + "/projects/missing/skills").status_code == 404
    assert client.get(url).json()["skills"] == [
        s | {"enabled": True} for s in catalog.list_skills()
    ]
    assert not (catalog.workspace.root(a) / ".agents").exists()
    for body in [
        {},
        [],
        {"enabled_extensions": [], "extra": 1},
        *({"enabled_extensions": v} for v in [None, "zeta", [1], [False]]),
    ]:
        assert client.put(url, json=body).status_code == 422
    for ids in [["bad"], ["zeta", "zeta"]]:
        assert client.put(url, json={"enabled_extensions": ids}).status_code == 400
    assert client.put(url, json={"enabled_extensions": []}).json() == {
        "enabled_extensions": [],
        "synced": [],
    }

    def fail(pid):
        raise OSError("private location")

    with monkeypatch.context() as patch:
        patch.setattr(catalog, "sync_project_skills", fail)
        response = client.put(url, json={"enabled_extensions": ["legacy"]})
        assert response.status_code == 500 and "private location" not in response.text
        assert response.json()["error"]["code"] == "skills_sync_failed"
        assert response.json()["error"]["hint"] and response.json()["trace_id"]
    assert client.get(url).json()["enabled_extensions"] == ["legacy"]
    assert client.post(url + "/sync").json() == {"synced": ["legacy"]}
    ref = catalog.directory / "zeta" / REF
    ref.rename(ref.with_suffix(".bak"))
    assert client.get(comp, params={"path": REF}).status_code == 404


def test_index(catalog, pair):
    a, _ = pair
    install(catalog.directory, "abc", description="First\npassword=synthetic")
    preview = catalog.prompt_skill_index(a, "critic")
    assert preview.splitlines()[1].startswith("- `zeta` (research ★)")
    assert "synthetic" not in preview and "[REDACTED]" in preview
    assert "MANUAL BODY" not in preview and "REFERENCE BODY" not in preview
    assert "★" not in catalog.prompt_skill_index(a)
    assert "★" not in catalog.prompt_skill_index(a, "analyst")
    from ace_lab.orchestrator.skills import PROMPT_INDEX_MAX_CHARS

    for i in range(12):
        install(catalog.directory, f"large-{i}", description="x" * 400)
    preview = catalog.prompt_skill_index(a)
    assert len(preview) <= PROMPT_INDEX_MAX_CHARS and "omitted" in preview.lower()
    assert all(line.endswith("refs: none") for line in preview.splitlines() if "large-" in line)
    assert all(t in preview for t in ["ace_lab_list_skills", "ace_lab_skill", "ace_lab_playbook"])
    catalog.set_project_skills(a, [])
    assert "no skills" in catalog.prompt_skill_index(a).lower()


def test_live_prompts(client, catalog, pair, monkeypatch):
    supervisor = client.app.state.supervisor
    a, _ = pair
    thread = supervisor.create_thread(a, "Test", agent_id="mock-acp", persona_id="critic")
    captured = []
    send = ACPClient.session_prompt

    def capture(acp, text):
        captured.append((acp.session_id, text))
        return send(acp, text)

    monkeypatch.setattr(ACPClient, "session_prompt", capture)
    supervisor.send_message(thread["id"], "first")
    catalog.set_project_skills(a, ["legacy"])
    supervisor.send_message(thread["id"], "second")
    (session, first), (loaded, second) = captured
    assert session and session == loaded
    tools = "(ace_lab_list_skills / ace_lab_playbook)"
    assert f"Skills: 2 enabled {tools} · ★: zeta\n" in first
    assert f"Skills: 1 enabled {tools}\n" in second
    assert second.startswith("[ACE Lab Context Update]\n")
    for text in (first, second):
        assert text.count("Skills: ") == 1 and "persona=critic access=read" in text
        assert text.index(supervisor.personas.instructions("critic")) < text.index("Skills: ")
        assert "legacy" not in text
        assert "MANUAL BODY" not in text and "REFERENCE BODY" not in text
    messages = supervisor.repo.list_messages(thread["id"])
    assert [m["content"] for m in messages if m["role"] == "user"] == ["first", "second"]


def test_real_stdio(client, catalog, pair, monkeypatch):
    from threading import Timer

    a, _ = pair
    state = client.app.state
    tid = state.supervisor.create_thread(a, "Review", agent_id="mock-acp", persona_id="critic")[
        "id"
    ]
    for i in range(14):
        install(catalog.directory, f"extra-{i}", description="x" * 380)
    enabled = ["zeta", *(f"extra-{i}" for i in range(14))]
    catalog.set_project_skills(a, enabled)
    assert "omitted" in catalog.prompt_skill_index(a)
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(catalog.directory.parent))
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", a)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "ace_lab", "mcp"],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        timer = Timer(45, proc.kill)
        timer.start()

        def rpc(method, params, number=None):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if number is not None:
                message["id"] = number
            print(json.dumps(message), file=proc.stdin, flush=True)
            if number is not None:
                return json.loads(proc.stdout.readline())["result"]

        def call(tool, args, error=None):
            result = rpc("tools/call", {"name": "ace_lab_" + tool, "arguments": args}, tool)
            data = result["structuredContent"]
            assert json.loads(result["content"][0]["text"]) == data
            assert bool(result.get("isError")) == bool(error)
            if error:
                assert data["error"]["code"] == error
            return data

        try:
            rpc(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "skills", "version": "1"},
                },
                1,
            )
            rpc("notifications/initialized", {})
            tools = rpc("tools/list", {}, 2)["tools"]
            assert len(tools) == 85
            assert {t["name"] for t in tools if t["name"].startswith("ace_lab_hub_")} == {
                "ace_lab_hub_overview", "ace_lab_hub_propose_stage",
                "ace_lab_hub_propose_review", "ace_lab_hub_propose_dispatch",
            }
            call("alpha_dossier", {"alpha_id": "../bad"}, "invalid_arguments")
            call("local_pnl_corr", {"alpha_ids": ["one"]}, "invalid_arguments")
            rows = call("list_skills", {})["skills"]
            assert [s["id"] for s in rows] == sorted(enabled)
            assert all(
                set(s)
                == {
                    "id",
                    "name",
                    "version",
                    "category",
                    "description",
                    "recommended_personas",
                    "references",
                }
                for s in rows
            )
            assert call("playbook", {"name": "Zeta"}) == {"name": "Zeta", "content": "MANUAL BODY"}
            assert call("skill", {"name": "zeta"})["component"] == "SKILL.md"
            assert call("skill", {"name": "Zeta", "component": REF}) == {
                "name": "Zeta",
                "component": REF,
                "content": catalog.load_component("zeta", REF),
            }
            for key in ["project_id", "thread_id", "access"]:
                call("list_skills", {key: "spoof"}, "access_denied")
            call("list_skills", {"extra": True}, "invalid_arguments")
            call("skill", {"name": "zeta", "component": "../legacy/SKILL.md"}, "invalid_arguments")
            call("propose_note", {}, "access_denied")
            catalog.set_project_skills(a, [])
            assert call("list_skills", {}) == {"skills": []}
            assert call("playbook", {"name": "zeta"})["content"] == "MANUAL BODY"
        finally:
            proc.stdin.close()
            assert proc.wait(timeout=10) == 0
            timer.cancel()
    for table in ("permission_log", "tool_calls"):
        assert len(state.repo.list_rows(table, thread_id=tid)) == 14


INVENTORY = {
    "ace-research-guide": ("research", "hypothesis-template"),
    "ace-gate-reviewer": ("governance", "gate-thresholds"),
    "ace-webview-research": ("research", "webview-safety"),
    "wqb-fastexpr-architect": ("alpha-design", "fastexpr-operators vector-and-repair-rules"),
    "wqb-data-discovery": ("data", "catalog-screening-checklist"),
    "wqb-simulation-tuner": ("simulation", "simulation-settings-matrix rescue-diagnosis-rules"),
    "wqb-evolution-campaigns": ("search", "campaign-and-controller-guide"),
    "wqb-master-regular": ("search", "run-safety payload-recipes"),
    "wqb-master-super": ("search", "super-syntax-and-safety super-payload-recipes"),
    "wqb-submission-readiness": ("governance", "submission-checklist"),
    "ace-lab-dashboard-builder": ("workbench", "watch-contract-and-blocks"),
    "ace-lab-orchestrator-lead": ("orchestration", "split-patterns"),
    "ace-lab-research-scribe": ("journal", "journal-and-memory-format"),
}


def test_installed_suite(client):
    service = client.app.state.skills
    assert [s["id"] for s in service.list_skills()] == sorted(INVENTORY)
    for key, (category, names) in INVENTORY.items():
        detail = service.get_skill_detail(key)
        raw = (service.directory / key / "SKILL.md").read_bytes()
        assert len(raw) <= 2000 and len(raw.decode().splitlines()) <= 25
        assert len(detail["description"]) <= 120
        assert detail["category"] == category and detail["recommended_personas"]
        assert detail["playbook_md"].strip() and detail["skill_md"] == raw.decode()
        assert "ts_ir" not in detail["skill_md"] and "ts_ir" not in detail["playbook_md"]
        refs = [f"references/{name}.md" for name in names.split()]
        assert [ref["path"] for ref in detail["references"]] == refs
        for ref in detail["references"]:
            assert ref["path"] in detail["playbook_md"]
            body = service.load_component(key, ref["path"])
            assert ref["bytes"] == len(body.encode()) and ref["title"] in body
            assert "ts_ir" not in body
            if key == "wqb-submission-readiness":
                for text in (detail["playbook_md"], body):
                    assert "ZERO auto-submit" in text and "only a human" in text.lower()
    assert "# Research workflow" in service.load_playbook("ace-research-guide")


def test_webview_only_for_official_material_and_human_auth(client):
    from ace_lab.mcp_server.server import WEBVIEW_GUIDANCE, list_tool_descriptors
    from ace_lab.orchestrator.supervisor import _DESKTOP_ENVIRONMENT

    tools = list_tool_descriptors()
    webview = [tool for tool in tools if tool["name"].startswith("ace_lab_webview_")]
    assert len(tools) == 85 and len(webview) == 5
    assert "NEVER use WebView to search alphas" in WEBVIEW_GUIDANCE
    assert "human sign-in/Persona verification" in WEBVIEW_GUIDANCE
    assert WEBVIEW_GUIDANCE in _DESKTOP_ENVIRONMENT
    assert all(WEBVIEW_GUIDANCE in tool["description"] for tool in webview)
    directory = client.app.state.skills.directory
    for path in (
        "ace-webview-research/SKILL.md", "ace-webview-research/playbook.md",
        "ace-webview-research/references/webview-safety.md", "ace-research-guide/SKILL.md",
        "ace-research-guide/playbook.md", "wqb-data-discovery/playbook.md",
    ):
        assert WEBVIEW_GUIDANCE in (directory / path).read_text(encoding="utf-8")
