import shutil
import sys
from dataclasses import replace

import pytest
from ace_lab.orchestrator.personas import PersonaService
from ace_lab.orchestrator.routing import RoutingService
from ace_lab.orchestrator.skills import SkillService
from ace_lab.workspace.manager import WorkspaceManager


def test_routing_round_trip(settings, tmp_path):
    settings = replace(settings, config_dir=shutil.copytree(settings.config_dir, tmp_path / "cfg"))
    routing = RoutingService(settings)
    assert routing.resolve_agent(task_type="analysis") == "codex-acp"
    assert routing.resolve_agent(role="verifier") == "antigravity-acp"
    assert routing.command("mock-acp") == [sys.executable, "-m", "ace_lab.orchestrator.mock_acp"]
    assert routing.probe_adapters()["mock-acp"]["available"]
    config = routing.update_routing(
        {
            "tasks": {"chat": {"agent": "mock-acp"}},
            "orchestration": {"roles": {"worker": "mock-acp"}},
            "adapters": {"missing": {"command": r"C:\no such folder\missing.exe", "args": []}},
        }
    )
    assert config["tasks"]["chat"]["effort"] == "medium"
    assert RoutingService(settings).resolve_agent(role="worker") == "mock-acp"
    assert not routing.probe_adapters()["missing"]["available"]
    path = settings.config_dir / "routing.toml"
    original = path.read_bytes()
    for patch in [
        {"tasks": {"chat": {"agent": "typo"}}},
        {"orchestration": {"roles": {"owner": "mock-acp"}}},
        {"adapters": {"bad": {"command": "", "args": "oops"}}},
        {"tasks": {"oops": {"agent": "mock-acp"}}},
    ]:
        with pytest.raises(ValueError):
            routing.update_routing(patch)
        assert path.read_bytes() == original


def test_persona_ceiling(settings, tmp_path):
    personas = PersonaService(settings)
    assert personas.clamp_access("critic", "read_write") == "read"
    assert personas.clamp_access("analyst", "read") == "read"
    assert personas.clamp_access(None) == "read_write"
    assert "Never edit" in personas.instructions("critic")
    assert personas.instructions("unknown") == ""
    assert personas.clamp_access("unknown", "read") == "read"
    missing = PersonaService(replace(settings, config_dir=tmp_path))
    assert missing.clamp_access("critic") == "read"
    assert missing.instructions("critic") == ""
    with pytest.raises(ValueError):
        personas.clamp_access("../critic")
    folder = shutil.copytree(settings.config_dir / "personas", tmp_path / "personas")
    critic = folder / "critic.md"
    critic.write_text(critic.read_text().replace('"read"', '"read_write"'))
    assert PersonaService(replace(settings, config_dir=tmp_path)).clamp_access("critic") == "read"


def test_enabled_stubs_and_components(settings, repo, sample_project):
    workspace = WorkspaceManager(settings, repo)
    project_id = workspace.create_project("Demo", workspace_path=sample_project)["id"]
    service = SkillService(workspace)
    config = sample_project / ".ace-lab/project.toml"
    config.write_text('enabled_extensions = ["ace-research-guide"]')
    service.sync_project_skills(project_id)
    name = "ace-research-guide"
    full = service.load_playbook(name)
    assert "# Research workflow" in full
    assert service.load_skill(name, "playbook.md") == full
    assert service.load_skill(name).startswith("---")
    for folder in [".agents", ".claude"]:
        root = sample_project / folder / "skills"
        stub = (root / name / "SKILL.md").read_text(encoding="utf-8")
        assert "ace_lab_playbook" in stub and "# Research workflow" not in stub
        assert not (root / "ace-gate-reviewer/SKILL.md").exists()
    for component in ["../ace-gate-reviewer/playbook.md", r"..\secret.md", "C:/private.md"]:
        with pytest.raises(ValueError):
            service.load_skill(name, component)
    with pytest.raises(ValueError):
        service.load_playbook("../ace-research-guide")
    config.write_text("enabled_extensions = []")
    assert service.sync_project_skills(project_id) == []
    for folder in [".agents", ".claude"]:
        assert not (sample_project / folder / "skills" / name / "SKILL.md").exists()


def test_command_resolution_and_acp_mcp_env_format(settings, tmp_path, monkeypatch):
    from ace_lab.orchestrator.acp_client import ACPClient

    settings = replace(settings, config_dir=shutil.copytree(settings.config_dir, tmp_path / "cfg"))
    routing = RoutingService(settings)
    monkeypatch.setattr(
        shutil, "which", lambda cmd: r"C:\Program Files\nodejs\npx.CMD" if cmd == "npx" else None
    )
    resolved = routing.command("codex-acp")
    assert resolved[0] == r"C:\Program Files\nodejs\npx.CMD"
    assert resolved[1:] == ["-y", "@agentclientprotocol/codex-acp"]
    assert routing.command("mock-acp") == [sys.executable, "-m", "ace_lab.orchestrator.mock_acp"]

    client = ACPClient(
        routing.command("mock-acp"),
        settings,
        "proj-1",
        "thread-1",
        str(tmp_path),
        lambda *_: ("deny", "test"),
        lambda *_: None,
    )
    try:
        mcp_env = client.session_params["mcpServers"][0]["env"]
        assert isinstance(mcp_env, list)
        assert {item["name"]: item["value"] for item in mcp_env} == {
            "ACE_LAB_HOME": str(settings.home),
            "ACE_LAB_PROJECT_ID": "proj-1",
            "ACE_LAB_THREAD_ID": "thread-1",
        }
        assert all(set(item.keys()) == {"name", "value"} for item in mcp_env)
    finally:
        client.close()
