import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.config import LAB_ROOT, Settings
from ace_lab.db.repository import LabRepository
from fastapi.testclient import TestClient

FAKE_SECRETS = [
    "sk-proj-fake123456789",
    "AIzaFake123456789",
    "ghp_Fake123456789",
    "xoxb-123456789-fake",
    "Bearer fake.credential",
    "password=hunter2",
    "token=fake_token",
    "secret=hidden",
    "api_key=sample_key",
]


@pytest.fixture(autouse=True)
def lab_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".ace-lab"
    home.mkdir()
    for name in ("HOST", "PORT", "KATYUSHA_TOKEN", "KATYUSHA_URL"):
        monkeypatch.delenv(f"ACE_LAB_{name}", raising=False)
    monkeypatch.setenv("ACE_LAB_HOME", str(home))
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(LAB_ROOT / "config"))
    monkeypatch.setenv("ACE_LAB_WATCH_TICK_SECONDS", "0")
    return home


@pytest.fixture
def settings(lab_home) -> Settings:
    return Settings.from_env()


@pytest.fixture
def repo(settings) -> LabRepository:
    return LabRepository(settings.db_path)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def sample_project(tmp_path: Path) -> Path:
    root = tmp_path / "sample"
    for directory in (
        "notes",
        "scripts",
        "work",
        "config/dashboards",
        ".ace-lab/config/dashboards",
    ):
        (root / directory).mkdir(parents=True)
    return root


@pytest.fixture
def fake_secrets():
    return FAKE_SECRETS.copy()


@pytest.fixture
def studio(client):
    fake = SimpleNamespace(
        paths=[],
        calls=[],
        effects={},
        deny=False,
        lost=False,
        expired=False,
        session={"ok": True, "remaining": 120, "display_name": "Test"},
        capabilities=dict.fromkeys(
            [
                "memetic_enabled",
                "evolution_live_enabled",
                "adaptive_search_enabled",
                "campaign_live_enabled",
                "campaign_admission_enabled",
                "telegram_enabled",
                "campaign_service_configured",
            ],
            False,
        )
        | {"version": "1", "active_jobs": 0},
    )

    def respond(request):
        path = request.url.raw_path.decode()
        fake.paths.append(path)
        if request.method == "GET":
            if path == "/api/healthz":
                return httpx.Response(200, json={"ok": True, "version": "1"})
            if path == "/api/session/status?passive=true":
                return httpx.Response(200, json=fake.session)
            assert path == "/api/meta/capabilities"
            return httpx.Response(401 if fake.expired else 200, json=fake.capabilities)
        assert path == "/api/ops-center/mcp/rpc"
        rpc = json.loads(request.content)
        fake.calls.append(rpc)
        key = rpc["id"]
        assert rpc["jsonrpc"] == "2.0" and rpc["method"] == "tools/call"
        assert key == rpc["params"]["arguments"]["request_id"]
        if fake.deny:
            data = {"code": "POLICY_DENIED"}
        else:
            assert fake.effects.setdefault(key, rpc) == rpc
            if fake.lost:
                fake.lost = False
                raise httpx.ReadTimeout("lost reply")
            data = (
                {"deduplicated": False}
                if rpc["params"]["name"] == "katyusha_queue_enqueue"
                else {"id": "p", "status": "preview", "order_changes": [], "links": []}
            )
            data.update(brain_calls=0, extra="discard")
        return httpx.Response(
            200,
            json={
                "id": key,
                "jsonrpc": "2.0",
                "result": {"isError": fake.deny, "structuredContent": data},
            },
        )

    client.app.state.bridge.transport = httpx.MockTransport(respond)
    return fake
