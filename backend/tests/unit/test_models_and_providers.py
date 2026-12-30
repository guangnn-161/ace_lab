import json
import shutil
import sys
from dataclasses import replace

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.db.repository import LabRepository
from ace_lab.db.schema import AGENT, TABLES
from ace_lab.orchestrator.direct_api_acp import DirectAPI
from ace_lab.orchestrator.models import ModelCatalogService, normalize_model
from ace_lab.orchestrator.routing import RoutingService
from fastapi.testclient import TestClient

PROFILE = {
    "kind": "direct_api",
    "provider_type": "openai_compat",
    "base_url": "https://example.org/v1",
    "api_key_env": "TEST_PROVIDER_KEY",
    "models": ["test-medium", "test-high"],
}


@pytest.fixture
def local(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    return replace(settings, config_dir=shutil.copytree(settings.config_dir, tmp_path / "cfg"))


def test_existing_threads_and_telemetry_upgrade(local, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setitem(
            TABLES,
            "agent_threads",
            tuple(
                AGENT if d.startswith("agent_id ") else d
                for d in TABLES["agent_threads"]
                if not d.startswith(("model_id ", "effort "))
            ),
        )
        patch.setitem(
            TABLES,
            "turn_tokens",
            tuple(
                d.replace("length(model) BETWEEN 1 AND 160", "length(model) BETWEEN 1 AND 120")
                for d in TABLES["turn_tokens"]
            ),
        )
        repo = LabRepository(local.db_path)
        pid = repo.create_project("old", local.home)["id"]
        thread = repo._create(
            "agent_threads",
            project_id=pid,
            agent_id="mock-acp",
            title="existing",
            access="read",
            status="ready",
        )
        tid = thread["id"]
        message = repo.add_message(tid, "user", "survives")
        repo.record_turn_tokens(tid, "mock-acp")
    repo = LabRepository(local.db_path)
    assert repo.list_messages(tid) == [message]
    assert repo.update_thread(tid, model_id="x" * 160, effort="ultra")["effort"] == "ultra"
    repo.record_turn_tokens(tid, "mock-acp", "x" * 160)
    assert len(repo.list_rows("turn_tokens", thread_id=tid)) == 2
    cleared = repo.update_thread(tid, agent_id=None, model_id=None, effort=None)
    assert all(cleared[k] is None for k in ("agent_id", "model_id", "effort"))


def test_provider_crud(local, monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "private-provider-value")
    with TestClient(create_app(local)) as client:
        url = "/api/v1/providers"
        for key in ("sk-not-a-name", "lowercase", "A B", "A", "A" * 65):
            bad = client.post(url, json=dict(PROFILE, id="test", api_key_env=key))
            assert bad.status_code == 400
            if len(key) > 1:
                assert key not in bad.text
        response = client.post(url, json=dict(PROFILE, id="test"))
        assert response.status_code == 201 and response.json()["env_set"]
        assert "private-provider-value" not in client.get(url).text
        routing = client.app.state.routing
        assert routing.command("test") == [
            sys.executable,
            "-m",
            "ace_lab.orchestrator.direct_api_acp",
            "--config-dir",
            str(local.config_dir),
            "--provider",
            "test",
        ]
        routing.update_routing({"tasks": {"chat": {"agent": "test", "model": "test-high"}}})
        assert client.delete(url + "/test").status_code == 409
        routing.update_routing(
            {"tasks": {"chat": {"agent": "mock-acp"}}, "orchestration": {"roles": {"solo": "test"}}}
        )
        assert client.delete(url + "/test").json()["error"]["code"] == "provider_in_use"
        routing.update_routing({"orchestration": {"roles": {"solo": "mock-acp"}}})
        assert client.delete(url + "/test").json() == {"deleted": "test"}
        assert "test" not in routing.load()["adapters"]
        assert client.post(url + "/mock-acp/test").json()["model_count"] == 1
        assert list(client.get(url + "/models?agent_id=mock-acp").json()["providers"]) == [
            "mock-acp"
        ]


def test_catalog(local, repo, monkeypatch):
    assert normalize_model("gpt-6.3-astra[high]") == {
        "id": "gpt-6.3-astra[high]",
        "name": "gpt-6.3-astra[high]",
        "family": "gpt-6.3-astra",
        "effort": "high",
        "description": None,
    }
    model = normalize_model("gemini-4-neon-xhigh")
    assert (model["family"], model["effort"]) == ("gemini-4-neon", "xhigh")
    assert normalize_model("ordinary-suffix")["effort"] is None
    routing = RoutingService(local)
    routing.add_provider("provider", PROFILE)
    service = ModelCatalogService(routing, repo, local)
    assert service.discover_provider("provider")["source"] == "static"
    monkeypatch.setenv("TEST_PROVIDER_KEY", "private-value")

    def get(client, url, **kwargs):
        assert url == PROFILE["base_url"] + "/models"
        return httpx.Response(
            200, json={"data": [{"id": "live-high"}]}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(httpx.Client, "get", get)
    live = service.discover_provider("provider", refresh=True)
    assert live["source"] == "live" and live["models"][0]["family"] == "live"
    assert repo.kv_get("models.catalog.provider") == live

    def offline(*args, **kwargs):
        raise httpx.ReadTimeout("private-value")

    monkeypatch.setattr(httpx.Client, "get", offline)
    assert service.discover_provider("provider")["source"] == "cached"
    fallback = service.discover_provider("provider", refresh=True)
    assert fallback["models"] == live["models"] and "private-value" not in str(fallback)


def test_acp_discovery_and_failure_isolation(local, repo, monkeypatch):
    from ace_lab.orchestrator import models

    class FakeClient:
        def __init__(self, command, *args, timeout):
            assert timeout == 18
            self.command = command

        def initialize(self):
            if "acp" in self.command:
                raise TimeoutError("private adapter detail")

        def session_new_full(self):
            return {
                "configOptions": [
                    {"category": "model", "options": [{"value": "agent[ultra]", "name": "Agent"}]}
                ]
            }

        def close(self):
            pass

    monkeypatch.setattr(models, "ACPClient", FakeClient)
    catalog = ModelCatalogService(RoutingService(local), repo, local).list_all()
    assert catalog["antigravity-acp"]["source"] == "unavailable"
    assert "private adapter detail" not in str(catalog)
    assert catalog["codex-acp"]["models"][0]["effort"] == "ultra"
    assert catalog["mock-acp"]["source"] == "static"


def test_direct_stdio(local):
    from contextlib import closing

    from ace_lab.orchestrator.acp_client import ACPClient

    routing = RoutingService(local)
    routing.add_provider("test", PROFILE)
    with closing(
        ACPClient(
            routing.command("test"),
            local,
            "project",
            "thread",
            str(local.home),
            lambda *_: ("deny", "test"),
            lambda _: None,
            timeout=8,
        )
    ) as client:
        client.initialize()
        result = client.session_new_full()
        assert result["models"]["currentModelId"] == "test-medium"
        assert client.session_set_model("test-high") == {}
        with pytest.raises(RuntimeError, match="Direct provider request failed"):
            client.session_prompt("No credentials, never make a network call")


@pytest.mark.parametrize(
    "kind,path,body",
    [
        (
            "openai_compat",
            "/chat/completions",
            {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            },
        ),
        (
            "anthropic",
            "/v1/messages",
            {
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 3, "output_tokens": 1},
            },
        ),
        (
            "gemini",
            "/models/test-high:generateContent",
            {
                "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 1},
            },
        ),
        (
            "ollama",
            "/api/chat",
            {"message": {"content": "ok"}, "prompt_eval_count": 3, "eval_count": 1},
        ),
    ],
)
def test_direct_api_turn(kind, path, body, monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "private-value")

    def handle(request):
        assert request.url.path == path
        assert ("private-value" in str(list(request.headers.values()))) == (kind != "ollama")
        assert b"hello" in request.content and b"private-value" not in request.content
        return httpx.Response(200, json=body)

    profile = dict(PROFILE, provider_type=kind, base_url="https://example.org")
    api = DirectAPI(profile, transport=httpx.MockTransport(handle))
    updates = []
    session = api.call("session/new", {}, updates.append)
    assert len(session["models"]["availableModels"]) == 2
    params = {"sessionId": session["sessionId"]}
    api.call("session/set_model", dict(params, modelId="test-high"), updates.append)
    result = api.call("session/prompt", dict(params, prompt=[{"text": "hello"}]), updates.append)
    assert updates[0]["update"]["content"]["text"] == "ok"
    assert result["usage"] == {"model": "test-high", "input_tokens": 3, "output_tokens": 1}
    assert "private-value" not in json.dumps([updates, result])
