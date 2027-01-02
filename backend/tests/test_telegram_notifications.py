"""Offline notification tests against real temporary Lab SQLite storage."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.config import Settings
from ace_lab.notifications import TelegramNotifier, telegram
from ace_lab.quant.brain import BrainClient, SessionExpired
from fastapi.testclient import TestClient

TOKEN = "12345678:" + "Ab-C_" * 7
CHAT = "-123456789"


@pytest.fixture
def config(settings):
    return replace(settings, telegram_enabled=True, telegram_bot_token=TOKEN, telegram_chat_id=CHAT)


@pytest.fixture
def delivery(monkeypatch):
    sent = []
    responses = []
    now = [1000.0]

    def post(url, *, payload, timeout, follow_redirects):
        assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        assert timeout == 10 and follow_redirects is False
        sent.append(payload)
        reply = responses.pop(0) if responses else (200, None)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(telegram, "_post", post)
    monkeypatch.setattr(telegram, "time", lambda: now[0])
    monkeypatch.setattr(telegram, "uniform", lambda a, b: 0)
    return SimpleNamespace(sent=sent, responses=responses, now=now)


@pytest.fixture
def brain():
    status = {"state": "inactive", "remaining": 0}

    def session_status(*, passive):
        assert passive is True
        return status.copy()

    return SimpleNamespace(status=status, session_status=session_status)


def test_config_defaults_and_env_only(tmp_path, monkeypatch, repo, brain, delivery):
    for name in ("ENABLED", "CHAT_ID", "BOT_TOKEN"):
        monkeypatch.delenv("ACE_LAB_TELEGRAM_" + name, raising=False)
    s = Settings.from_env()
    assert not s.telegram_enabled and s.telegram_expiry_warning_seconds == 900
    assert s.telegram_poll_seconds == 60 and s.telegram_max_retries == 5
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(tmp_path))
    (tmp_path / "lab.toml").write_text(f'telegram_bot_token="{TOKEN}"\ntelegram_chat_id="{CHAT}"\n')
    assert Settings.from_env().telegram_bot_token is None
    assert Settings.from_env().telegram_chat_id is None
    for cfg in (
        replace(s, telegram_bot_token=TOKEN, telegram_chat_id=CHAT),
        replace(s, telegram_enabled=True, telegram_chat_id=CHAT),
        replace(s, telegram_enabled=True, telegram_bot_token=TOKEN),
        replace(s, telegram_enabled=True, telegram_bot_token=TOKEN + "/x", telegram_chat_id=CHAT),
    ):
        service = TelegramNotifier(cfg, repo, brain)
        assert not service.status_summary()["effective_enabled"]
        service.on_auth_event({"type": "SESSION_REQUIRED"})
        service.check_session_once()
    assert not delivery.sent
    monkeypatch.setenv("ACE_LAB_TELEGRAM_ENABLED", "true")
    monkeypatch.setenv("ACE_LAB_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("ACE_LAB_TELEGRAM_CHAT_ID", CHAT)
    s = Settings.from_env()
    assert TelegramNotifier(s, repo, brain).status_summary()["effective_enabled"]
    assert CHAT not in repr(s) and TOKEN not in repr(s)
    monkeypatch.setenv("ACE_LAB_TELEGRAM_ENABLED", "maybe")
    with pytest.raises(ValueError):
        Settings.from_env()


@pytest.mark.parametrize("value", ["", "1,2", " 123", "@name", "-", "3.14", "+12", "1\n"])
def test_invalid_single_chat(monkeypatch, value):
    monkeypatch.setenv("ACE_LAB_TELEGRAM_CHAT_ID", value)
    with pytest.raises(ValueError, match="chat ID"):
        Settings.from_env()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"telegram_expiry_warning_seconds": 59},
        {"telegram_expiry_warning_seconds": 7201},
        {"telegram_poll_seconds": float("nan")},
        {"telegram_poll_seconds": float("inf")},
        {"telegram_poll_seconds": 4.99},
        {"telegram_poll_seconds": 3601},
        {"telegram_max_retries": -1},
        {"telegram_max_retries": 11},
        {"telegram_enabled": "false"},
    ],
)
def test_bad_settings(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


def test_expiry_generation_recovery_and_restart(config, repo, brain, delivery):
    notifier = TelegramNotifier(config, repo, brain)
    brain.status.update(state="valid", remaining=901)
    notifier.check_session_once()
    assert not delivery.sent
    for remaining in (900, 899, 1):
        brain.status.update(remaining=remaining)
        TelegramNotifier(config, repo, brain).check_session_once()
    assert len(delivery.sent) == 1 and "SESSION_EXPIRING" in delivery.sent[0]["text"]
    brain.status.update(remaining=902)
    notifier.check_session_once()
    brain.status.update(remaining=55)
    notifier.check_session_once()
    assert len(delivery.sent) == 2
    brain.status.update(state="inactive", remaining=0, expires_at=999)
    notifier.check_session_once()
    assert "AUTH_REQUIRED" in delivery.sent[-1]["text"]


def test_coalescing_across_workers_and_restart(config, repo, brain, delivery):
    def worker(kind):
        notifier = TelegramNotifier(config, repo, brain)
        notifier.on_auth_event({"type": kind})
        notifier.check_session_once()

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(worker, ["SESSION_REQUIRED", "AUTH_REQUIRED", "WAITING_AUTH"] * 4))
    worker("AUTH_REQUIRED")
    worker("biometric_required")
    worker("biometric_required")
    assert len(delivery.sent) == 2
    assert "AUTH_REQUIRED" in delivery.sent[0]["text"]
    assert "BIOMETRIC_REQUIRED" in delivery.sent[1]["text"]


def test_ignore_sign_out_and_non_auth(config, repo, brain, delivery):
    notifier = TelegramNotifier(config, repo, brain)
    for code in ("signed_out", "REGION_REQUIRED", "SessionExpired", "unrelated"):
        notifier.on_auth_event({"type": code})
        notifier.check_session_once()
    notifier.on_job_updated({"id": "job-1", "status": "FAILED", "error": "REGION_REQUIRED"})
    brain.status.update(state="signed_out", error_code="AUTH_REQUIRED")
    notifier.check_session_once()
    assert not delivery.sent
    brain.status.update(state="inactive", error_code="SESSION_REQUIRED")
    notifier.check_session_once()
    assert len(delivery.sent) == 1


def test_job_shapes_and_leak_protection(config, repo, brain, delivery, caplog):
    caplog.set_level(logging.DEBUG)
    notifier = TelegramNotifier(config, repo, brain)
    private = (
        f"password=hunter2 {TOKEN} Cookie: t=xyz; sessionid=abc; SID=def "
        "ticket_id=qwerty inq_abc https://withpersona.com/?inquiry=details "
        "https://api.worldquantbrain.com/authentication/xyz rank(close) traceback"
    )
    jobs = [
        {
            "id": "job-1",
            "kind": "master_regular",
            "status": "COMPLETED",
            "result_json": json.dumps(
                {
                    "run_id": "mr_123456abcdef",
                    "final_state": "WAITING_AUTH",
                    "send_used": 8,
                    "send_cap": 100,
                    "expression": private,
                }
            ),
        },
        {
            "id": "job-2",
            "kind": "master_super",
            "status": "FAILED",
            "error": "SessionExpired",
            "done": 4,
            "total": 7,
        },
        {
            "id": private,
            "status": "FAILED",
            "error": private,
            "checkpoint_json": json.dumps({"meta": {"error_code": "WAITING_AUTH"}}),
        },
        {"id": "job-4", "status": "FAILED", "result": {"final_state": "WAITING_AUTH"}},
    ]
    for job in jobs * 2:
        notifier.on_job_updated({**job, "message": private})
    notifier.check_session_once()
    assert len(delivery.sent) == 4
    assert "mr_123456abcdef" in delivery.sent[0]["text"] and "8/100" in delivery.sent[0]["text"]
    assert "job-2" in delivery.sent[1]["text"] and "4/7" in delivery.sent[1]["text"]
    assert "paused" in delivery.sent[0]["text"] and "resume" in delivery.sent[0]["text"]
    for item in delivery.sent[1:]:
        assert "FAILED" in item["text"] and "retry" in item["text"]
        assert "paused" not in item["text"].lower()
    for payload in delivery.sent:
        assert payload == {
            "chat_id": CHAT,
            "text": payload["text"],
            "protect_content": True,
            "disable_web_page_preview": True,
        }
        assert (
            "Open ACE Lab -> Sign in to BRAIN -> complete verification"
            in payload["text"]
        )
    summary = notifier.status_summary()
    assert set(summary) == {
        "enabled",
        "configured",
        "chat_configured",
        "effective_enabled",
        "last_event_at",
        "last_event_kind",
        "pending_retries",
        "sent_count",
        "dropped_count",
    }
    stored = json.dumps(repo.kv_list_prefix("telegram."))
    assert CHAT not in str(summary) + stored + caplog.text
    for value in private.split():
        assert value not in str(delivery.sent) + caplog.text + stored + str(summary)


def test_durable_backoff_and_exhaustion(config, repo, brain, delivery, caplog):
    cfg = replace(config, telegram_max_retries=3)
    delivery.responses.extend([TimeoutError(TOKEN), (503, None), (429, "45"), (500, None)])
    notifier = TelegramNotifier(cfg, repo, brain)
    notifier.on_auth_event({"type": "AUTH_REQUIRED"})
    notifier.check_session_once()
    for attempt, delay in enumerate([5, 10, 45], 1):
        delivery.now[0] += delay - 0.1
        notifier.check_session_once()
        assert len(delivery.sent) == attempt
        assert notifier.status_summary()["pending_retries"] == 1
        delivery.now[0] += 0.1
        TelegramNotifier(cfg, repo, brain).check_session_once()
    delivery.now[0] += 1000
    notifier.check_session_once()
    assert len(delivery.sent) == 4
    assert notifier.status_summary()["dropped_count"] == 1
    assert notifier.status_summary()["pending_retries"] == 0
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("code", [400, 401, 403, 404, 302])
def test_permanent_errors(config, repo, brain, delivery, code):
    delivery.responses.append((code, None))
    notifier = TelegramNotifier(config, repo, brain)
    notifier.on_auth_event({"type": "AUTH_REQUIRED"})
    notifier.check_session_once()
    assert notifier.status_summary()["pending_retries"] == 0
    assert notifier.status_summary()["dropped_count"] == 1


@pytest.mark.parametrize("hook", [True, False])
def test_recovery_cancels_retry(config, repo, brain, delivery, hook):
    delivery.responses.append((503, None))
    notifier = TelegramNotifier(config, repo, brain)
    notifier.on_auth_event({"type": "biometric_required"})
    notifier.check_session_once()
    assert notifier.status_summary()["pending_retries"] == 1
    delivery.now[0] += 100
    if hook:
        notifier.on_auth_event({"type": "authenticated"})
    else:
        brain.status.update(state="valid", remaining=901)
    notifier.check_session_once()
    assert notifier.status_summary()["pending_retries"] == 0
    assert len(delivery.sent) == 1


def test_https_boundary(config, repo, brain, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    connection = Mock()
    response = connection.return_value.getresponse.return_value
    response.status = 302
    response.getheader.return_value = None
    response.read.return_value = TOKEN.encode()
    monkeypatch.setattr(telegram, "HTTPSConnection", connection)
    notifier = TelegramNotifier(config, repo, brain)
    notifier.on_auth_event({"type": "AUTH_REQUIRED"})
    notifier.check_session_once()
    connection.assert_called_once_with("api.telegram.org", timeout=10)
    client = connection.return_value
    client.request.assert_called_once()
    method, path, body, headers = client.request.call_args.args
    assert method == "POST" and path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(body)["chat_id"] == CHAT
    assert headers == {"Content-Type": "application/json"}
    response.read.assert_not_called()
    client.close.assert_called_once()
    assert TOKEN not in caplog.text and CHAT not in caplog.text
    with pytest.raises(ValueError):
        telegram._post("https://other.example/", payload={}, timeout=10, follow_redirects=False)


def test_sanitized_brain_hook_and_observer_isolation(settings, caplog):
    def handle(request):
        if request.method == "OPTIONS":
            return httpx.Response(200, json={"records": [{"region": "USA"}]})
        if request.url.path == "/authentication":
            return httpx.Response(401, headers={"Location": "/authentication/inq_private"})
        if request.url.path == "/authentication/inq_private":
            return httpx.Response(200, json={"user": {"id": "private"}, "expiry": 3600})
        return httpx.Response(401)

    brain = BrainClient(settings, transport=httpx.MockTransport(handle))
    events = []
    brain.auth_event_hook = events.append
    try:
        brain.begin_login("test@example.invalid", "fake", remember=False)
        brain.complete_login()
        with pytest.raises(SessionExpired) as exc:
            brain._request("GET", "/test")
        assert exc.value.rejected
        brain.sign_out()
        assert events == [
            {"type": "biometric_required"},
            {"type": "authenticated"},
            {"type": "AUTH_REQUIRED"},
        ]
        brain.auth_event_hook = Mock(side_effect=RuntimeError(TOKEN))
        assert brain.begin_login("test@example.invalid", "fake", remember=False)["status"] == (
            "biometric_required"
        )
        assert TOKEN not in caplog.text
    finally:
        brain.close()


def test_job_runner_wiring_and_pytest_lifecycle(config, delivery, monkeypatch):
    monkeypatch.delenv("ACE_LAB_EXTERNAL_QUANT_URL", raising=False)
    app = create_app(config)
    notifier = app.state.telegram
    engine = app.state.quant

    def pause(progress):
        progress(2, 5, checkpoint={"run_id": "ms_123456abcdef"})
        raise SessionExpired("private exception")

    with TestClient(app):
        assert notifier._thread is None
        assert engine.brain.auth_event_hook == notifier.on_auth_event
        job_id = engine.jobs.submit("master_super", pause)
        engine.jobs.close()
        job = engine.jobs.get(job_id)
        assert job["error"] == "SessionExpired" and job["status"] == "FAILED"
        assert json.loads(job["result_json"]) == {"error_code": "WAITING_AUTH"}
        assert not delivery.sent
        notifier.check_session_once()
        assert len(delivery.sent) == 1
        assert "ms_123456abcdef" in delivery.sent[0]["text"] and "2/5" in delivery.sent[0]["text"]
        assert "FAILED" in delivery.sent[0]["text"] and "WAITING_AUTH" in delivery.sent[0]["text"]
        assert "paused" not in delivery.sent[0]["text"].lower()
        assert "private exception" not in str(delivery.sent)


def test_rejected_session_only(config, repo, brain, delivery):
    exc = SessionExpired("Choose a region")
    brain.session_status = Mock(side_effect=exc)
    notifier = TelegramNotifier(config, repo, brain)
    notifier.check_session_once()
    assert not delivery.sent
    exc.rejected = True
    notifier.check_session_once()
    assert len(delivery.sent) == 1
    assert "AUTH_REQUIRED" in delivery.sent[0]["text"]


def test_expired_session_supersedes_expiry_retry(config, repo, brain, delivery):
    notifier = TelegramNotifier(config, repo, brain)
    delivery.responses.append((503, None))
    brain.status.update(state="valid", remaining=1)
    notifier.check_session_once()
    delivery.now[0] += 10
    brain.status.update(state="inactive", remaining=0, expires_at=1001)
    notifier.check_session_once()
    assert len(delivery.sent) == 2
    assert "AUTH_REQUIRED" in delivery.sent[-1]["text"]
    assert notifier.status_summary()["pending_retries"] == 0


def test_worker_passive_start_and_stop(config, repo, brain, delivery, monkeypatch):
    checked = Event()

    def status(*, passive):
        if passive:
            checked.set()
        return {"state": "inactive"}

    brain.session_status = status
    notifier = TelegramNotifier(config, repo, brain)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    try:
        notifier.start()
        assert checked.wait(3)
        worker = notifier._thread
        notifier.start()
        assert notifier._thread is worker
    finally:
        notifier.stop()
    assert not worker.is_alive() and not delivery.sent
