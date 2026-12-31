"""Offline checks for saved BRAIN credentials and session renewal."""

import base64
import json
import os

import httpx
import pytest
from ace_lab.quant import BrainClient, SessionExpired
from ace_lab.quant.credentials import CredentialStore, mask_email
from ace_lab.quant.router import QuantEngine
from ace_lab.redaction import is_secret_filename
from fastapi.testclient import TestClient

EMAIL = "sample@example.invalid"
PASSWORD = " fixture-secret-value "
AUTH = "Basic " + base64.b64encode(f"{EMAIL}:{PASSWORD}".encode()).decode()
LOGIN = "/api/settings/login"


@pytest.fixture
def store(settings):
    return CredentialStore(settings.home / "secrets" / "brain_credentials.json")


@pytest.mark.parametrize(
    ("email", "hint"),
    [
        (EMAIL, "sa***@example.invalid"),
        ("a@x", "a***@x"),
        ("ab@x", "a***@x"),
        ("abc@x", "ab***@x"),
        ("", "***"),
        ("missing", "***"),
        ("a@b@c", "***"),
        ("@x", "***"),
        ("a@", "***"),
    ],
)
def test_mask_email(email, hint):
    assert mask_email(email) == hint


def test_store_round_trip(store):
    assert is_secret_filename("brain_credentials.json")
    empty = {"credentials_saved": False, "saved_email_hint": None, "storage_scheme": None}
    assert store.load() is None and store.status() == empty
    status = store.save(EMAIL, PASSWORD)
    assert (
        status
        == store.status()
        == {
            "credentials_saved": True,
            "saved_email_hint": "sa***@example.invalid",
            "storage_scheme": "dpapi" if os.name == "nt" else "file_0600",
        }
    )
    raw = store.path.read_bytes()
    assert PASSWORD.strip().encode() not in raw and EMAIL.encode() not in raw
    data = json.loads(raw)
    if os.name == "nt":
        assert "payload" not in data
        assert PASSWORD.encode() not in base64.b64decode(data["ciphertext"])
    else:
        assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.load() == (EMAIL, PASSWORD)
    store.clear()
    store.clear()
    assert not store.path.exists() and store.load() is None and store.status() == empty


@pytest.mark.parametrize(
    "email,password", [("", PASSWORD), (EMAIL, ""), (None, PASSWORD), (EMAIL, 1)]
)
def test_store_rejects_invalid_input(store, email, password):
    with pytest.raises(ValueError):
        store.save(email, password)
    assert not store.path.exists()


def test_corrupt_credentials(store):
    store.save(EMAIL, PASSWORD)
    data = json.loads(store.path.read_bytes())
    field = "ciphertext" if os.name == "nt" else "payload"
    for raw in (
        "{",
        "[]",
        "null",
        "{}",
        json.dumps({**data, "scheme": "unknown"}),
        json.dumps({**data, field: None}),
        json.dumps({**data, "email_hint": ""}),
    ):
        store.path.write_text(raw, encoding="utf-8")
        assert store.load() is None and not store.status()["credentials_saved"]
    for value in ("not-base64", data[field][:-8], "e30="):
        store.path.write_text(json.dumps({**data, field: value}), encoding="utf-8")
        assert store.load() is None


def transport(status=200, location=None, calls=None):
    def respond(request):
        if calls is not None:
            calls.append((request.method, request.url.path))
        if request.method == "OPTIONS":
            return httpx.Response(200, json={"records": [{"region": "USA"}]})
        code = 200
        if request.method == "POST" and request.url.path == "/authentication":
            assert request.headers["Authorization"] == AUTH
            code = status
            if code >= 400:
                return httpx.Response(code, headers={"Location": location} if location else {})
        return httpx.Response(
            code,
            headers={"Set-Cookie": "mock=fixture; Path=/; Secure"},
            json={"user": {"id": "example"}, "token": {"expiry": 600}},
        )

    return httpx.MockTransport(respond)


@pytest.mark.parametrize("status", [200, 201])
def test_direct_login(settings, store, status):
    brain = BrainClient(settings, transport=transport(status))
    result = brain.begin_login(f"  {EMAIL}  ", PASSWORD, remember=True)
    assert result["ok"] and result["credentials_saved"]
    assert result["saved_email_hint"] == "sa***@example.invalid"
    assert PASSWORD.strip() not in json.dumps(result)
    assert store.load() == (EMAIL, PASSWORD)
    brain.close()


@pytest.mark.parametrize("forget", [False, True])
def test_biometric_login(settings, store, forget):
    calls = []
    brain = BrainClient(settings, transport=transport(401, "/authentication/verify", calls))
    ticket = brain.begin_login(EMAIL, PASSWORD)
    assert ticket["state"] == "biometrics" and store.load() is None
    if forget:
        brain.forget_credentials()
    assert not brain.session_status(passive=False)["ok"]
    assert calls == [("POST", "/authentication")]
    result = brain.complete_login(ticket["ticket_id"])
    assert result["ok"] and result["credentials_saved"] is (not forget)
    assert store.load() == (None if forget else (EMAIL, PASSWORD))
    brain.close()


def test_biometric_login_403_returns_pending(settings, store):
    polls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        if request.method == "POST" and request.url.path == "/authentication":
            return httpx.Response(401, headers={"Location": "/authentication/persona?inquiry=inq_1"})
        if request.method == "POST" and request.url.path == "/authentication/persona":
            polls += 1
            if polls == 1:
                return httpx.Response(403)
            return httpx.Response(201, json={"user": {"id": "U1"}, "token": {"expiry": 3600}})
        if request.method == "OPTIONS" and request.url.path == "/simulations":
            return httpx.Response(200, json={"records": []})
        return httpx.Response(404)

    brain = BrainClient(settings, transport=httpx.MockTransport(handler))
    ticket = brain.begin_login(EMAIL, PASSWORD, remember=True)
    assert ticket["state"] == "biometrics"
    pending = brain.complete_login(ticket["ticket_id"])
    assert pending["state"] == "pending" and not pending["ok"]
    assert pending["ticket_id"] == ticket["ticket_id"]
    assert brain._pending_save == (EMAIL, PASSWORD)
    assert store.load() is None
    done = brain.complete_login(ticket["ticket_id"])
    assert done["ok"] and done["credentials_saved"]
    assert store.load() == (EMAIL, PASSWORD)
    brain.close()


def test_biometric_login_410_clears_expired_ticket(settings, store):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/authentication":
            return httpx.Response(401, headers={"Location": "/authentication/persona?inquiry=inq_exp"})
        if request.method == "POST" and request.url.path == "/authentication/persona":
            return httpx.Response(410)
        return httpx.Response(404)

    brain = BrainClient(settings, transport=httpx.MockTransport(handler))
    ticket = brain.begin_login(EMAIL, PASSWORD, remember=True)
    with pytest.raises(SessionExpired, match="Verification link expired"):
        brain.complete_login(ticket["ticket_id"])
    assert brain._ticket == {}
    assert brain._pending_save is None
    assert store.load() is None
    brain.close()


@pytest.mark.parametrize(
    "status,location,error",
    [
        (401, None, SessionExpired),
        (401, "https://example.invalid/verify", ValueError),
        (500, None, httpx.HTTPStatusError),
    ],
)
def test_login_failure(settings, store, status, location, error):
    brain = BrainClient(settings, transport=transport(status, location))
    with pytest.raises(error):
        brain.begin_login(EMAIL, PASSWORD)
    assert brain._pending_save is None and store.load() is None
    brain.close()


def test_missing_input_and_opt_out(settings, store):
    brain = BrainClient(settings, transport=transport())
    for args in [(None, None), (EMAIL, ""), (" ", PASSWORD)]:
        with pytest.raises(ValueError, match="Email and password are required"):
            brain.begin_login(*args)
    assert brain.begin_login(EMAIL, PASSWORD, remember=False)["ok"]
    assert store.load() is None
    brain.close()


def test_storage_failure_keeps_session(settings, store, monkeypatch):
    def fail(*args):
        raise OSError("Cannot save")

    if os.name == "nt":
        monkeypatch.setattr("ace_lab.quant.credentials._dpapi", fail)
    else:
        monkeypatch.setattr(CredentialStore, "save", fail)
    brain = BrainClient(settings, transport=transport())
    assert brain.begin_login(EMAIL, PASSWORD)["ok"]
    assert brain._pending_save is None and not store.path.exists()
    brain.close()


def test_saved_login_and_forget(settings, store):
    store.save(EMAIL, PASSWORD)
    before = store.path.read_bytes()
    brain = BrainClient(settings, transport=transport())
    with pytest.raises(ValueError):
        brain.begin_login(EMAIL, None)
    assert brain.begin_login(None, None)["ok"]
    assert store.path.read_bytes() == before
    result = brain.forget_credentials()
    assert result["ok"] and not result["credentials_saved"] and not store.path.exists()
    brain.begin_login(EMAIL, PASSWORD)
    assert brain.sign_out(forget_credentials=True)["status"] == "signed_out"
    assert not store.path.exists()
    brain.close()


def test_renew_and_sign_out(settings, store):
    store.save(EMAIL, PASSWORD)
    calls = []
    brain = BrainClient(settings, transport=transport(calls=calls))
    assert not brain.session_status(passive=True)["ok"] and not calls
    assert brain.session_status(passive=False)["ok"]
    assert calls == [("POST", "/authentication"), ("OPTIONS", "/simulations")]
    brain.close()

    calls.clear()
    brain = BrainClient(settings, transport=transport(calls=calls))
    status = brain.session_status(passive=True)
    assert status["ok"] and not status["probing"] and not calls
    assert brain.session_status(passive=False)["ok"]
    assert calls == [("GET", "/authentication"), ("OPTIONS", "/simulations")]
    calls.clear()
    assert brain.sign_out()["credentials_saved"]
    assert not brain.session_status(passive=False)["ok"] and not calls
    assert brain.begin_login()["ok"]
    brain.close()


def test_rejected_cookie_renews_once(settings, store):
    store.save(EMAIL, PASSWORD)
    calls = []
    success = transport(calls=calls)

    def respond(request):
        if request.method == "GET":
            calls.append((request.method, request.url.path))
            return httpx.Response(401)
        return success.handle_request(request)

    brain = BrainClient(settings, transport=httpx.MockTransport(respond))
    brain._client.cookies.set("mock", "expired")
    assert brain.session_status(passive=False)["ok"]
    assert calls == [
        ("GET", "/authentication"),
        ("POST", "/authentication"),
        ("OPTIONS", "/simulations"),
    ]
    brain.close()


def test_unverified_renewal_discards_new_session(settings, store):
    store.save(EMAIL, PASSWORD)

    def respond(request):
        return httpx.Response(200, json={}, headers={"Set-Cookie": "mock=unverified"})

    brain = BrainClient(settings, transport=httpx.MockTransport(respond))
    assert not brain.session_status(passive=False)["ok"]
    assert not brain._client.cookies and not brain._ticket and not brain._client.is_closed
    assert store.load() == (EMAIL, PASSWORD)
    brain.close()


@pytest.mark.parametrize(
    "status,location", [(401, "/authentication/verify"), (401, None), (503, None)]
)
def test_failed_renewal_stays_idle(settings, store, status, location):
    store.save(EMAIL, PASSWORD)
    calls = []
    brain = BrainClient(settings, transport=transport(status, location, calls))
    assert not brain.session_status(passive=False)["ok"]
    assert brain.login_status()["state"] == "idle" and not brain._ticket
    assert calls == [("POST", "/authentication")]
    brain.close()


@pytest.mark.parametrize("action", ["sign_out", "forget_credentials"])
def test_renewal_superseded(settings, store, action):
    store.save(EMAIL, PASSWORD)

    def respond(request):
        getattr(brain, action)()
        return httpx.Response(200, json={"id": "example"}, headers={"Set-Cookie": "mock=fixture"})

    brain = BrainClient(settings, transport=httpx.MockTransport(respond))
    assert not brain.session_status(passive=False)["ok"]
    assert brain.verified_identity() is None
    brain.close()


def test_engine_login_endpoints(settings, store, caplog):
    engine = QuantEngine(settings, brain_transport=transport())
    body = {"email": EMAIL, "password": PASSWORD}
    try:
        with TestClient(engine.app) as api:
            assert not api.get(f"{LOGIN}/status").json()["credentials_saved"]
            assert api.post(f"{LOGIN}/begin", json={}).status_code == 400
            once = api.post(f"{LOGIN}/begin", json={**body, "remember": False})
            assert once.json()["ok"] and not store.path.exists()
            result = api.post(f"{LOGIN}/begin", json=body)
            status = api.get(f"{LOGIN}/status")
            assert result.json() == status.json() and result.json()["credentials_saved"]
            assert api.post(f"{LOGIN}/signout").json()["credentials_saved"]
            saved = api.post(f"{LOGIN}/begin", json={})
            assert saved.json()["ok"]
            forgot = api.post(f"{LOGIN}/forget")
            assert forgot.json()["ok"] and not store.path.exists()
            assert api.post(f"{LOGIN}/begin", json=body).json()["credentials_saved"]
            out = api.post(f"{LOGIN}/signout", json={"forget_credentials": True})
            assert not out.json()["ok"] and not store.path.exists()
            for response in (once, result, status, saved, forgot, out):
                assert PASSWORD.strip() not in response.text and "ciphertext" not in response.text
            assert PASSWORD.strip() not in caplog.text and AUTH not in caplog.text
    finally:
        engine.close()


def test_forget_via_studio_proxy(client, store):
    store.save(EMAIL, PASSWORD)
    response = client.post("/api/studio/settings/login/forget", json={})
    assert response.status_code == 200
    assert not response.json()["credentials_saved"] and not store.path.exists()
