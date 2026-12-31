import pickle
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from ace_lab.config import Settings
from ace_lab.quant import BrainClient, CatalogService, QuantDB, SessionExpired
from ace_lab.quant.fastexpr import compute_expression_budget, validate_expression
from ace_lab.quant.migrate import migrate_from_legacy


def test_catalog_and_budget(tmp_path: Path):
    db = QuantDB(tmp_path / "quant.db")
    with db.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        conn.execute(
            "INSERT INTO catalog_field_concepts(field_id,dataset_id) VALUES ('x','prices')"
        )
        conn.execute(
            "INSERT INTO catalog_field_availability(field_id,instrument,region,delay,"
            "universe) VALUES ('x','EQUITY','USA',0,'TOP500')"
        )
    catalog = CatalogService(db, None)
    assert len(catalog.list_operators()["operators"]) >= 60
    assert catalog.list_fields(region="USA", delay=0)["fields"][0]["id"] == "x"
    assert catalog.list_fields(delay=1)["total"] == 0
    expr = "a=ts_backfill(x, 20); group_rank(-a, industry)"
    assert catalog.validate_expressions([expr])["results"][0]["ok"]
    budget = catalog.expression_budget(expr)
    assert budget["operators_pp"] == 2 and budget["single_dataset"]
    assert budget["fields"] == ["x"] and budget["excluded_grouping_fields"] == ["industry"]
    assert not compute_expression_budget("x+y+z+w")["pp_budget_ok"]
    for bad in ("ts_mean(x)", "rank(y)", "x +", "rank(x,,)", "bogus(x)"):
        assert not validate_expression(bad, fields=["x"])["ok"]
    rows = catalog.expand_templates(["{field}-{field2}"], ["x", "y"], max_combos=1)
    assert [r["expr"] for r in rows["results"]] == ["x-y"]
    saved = catalog.save_template("rank", "rank({field})")
    assert catalog.delete_template(saved["id"])


def test_migration(tmp_path: Path):
    source, target = tmp_path / "old.db", tmp_path / "new.db"
    conn = sqlite3.connect(source)
    conn.executescript(
        "CREATE TABLE sim_results(id INTEGER PRIMARY KEY,alpha_id,extra);"
        "CREATE TABLE trial_metrics(id);"
    )
    conn.executemany("INSERT INTO sim_results VALUES (?, 'abc', 1)", ((i,) for i in range(5001)))
    conn.commit()
    conn.close()
    before = source.read_bytes()
    for _ in range(2):
        result = migrate_from_legacy(source, target)
        assert result["quick_check"] == "ok" and result["tables"]["sim_results"] == 5001
    assert source.read_bytes() == before
    with QuantDB(target).connect() as conn:
        assert conn.execute("SELECT count(*) FROM sim_results").fetchone()[0] == 5001
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='trial_metrics'").fetchone()
    unsafe = tmp_path / "session.pkl"
    unsafe.write_bytes(pickle.dumps(eval))
    with pytest.raises(pickle.UnpicklingError):
        migrate_from_legacy(source, target, legacy_session_pkl=unsafe, secrets_dir=tmp_path)


def test_recordsets_and_options(tmp_path: Path):
    def respond(request: httpx.Request):
        if request.method == "OPTIONS":
            choices = {
                "instrumentType": ["EQUITY"],
                "region": {"EQUITY": ["USA"]},
                "delay": {"EQUITY": {"USA": [1]}},
                "universe": {"EQUITY": {"USA": {"1": ["TOP500"]}}},
                "neutralization": {"EQUITY": {"USA": ["NONE"]}},
            }
            settings = {k: {"choices": v} for k, v in choices.items()}
            return httpx.Response(
                200, json={"actions": {"POST": {"settings": {"children": settings}}}}
            )
        if request.url.path.endswith("/pnl"):
            return httpx.Response(
                200,
                json={
                    "schema": {"properties": [{"name": "pnl"}, {"name": "date"}]},
                    "records": [[5, "2025-01-01T00:00:00Z"], [2, "2025-01-02"]],
                },
            )
        return httpx.Response(401)

    brain = BrainClient(Settings(home=tmp_path), transport=httpx.MockTransport(respond))
    assert brain.get_options(refresh=True)["records"] == [
        {
            "instrument": "EQUITY",
            "region": "USA",
            "delay": 1,
            "universes": ["TOP500"],
            "neutralizations": ["NONE"],
        }
    ]
    pnl = brain.get_alpha_pnl("abc")
    assert pnl["points"][0] == {"date": "2025-01-01", "pnl": 5}
    assert pnl["max_drawdown"] == 3
    with pytest.raises(SessionExpired):
        brain.get_self_corr("abc")
    with pytest.raises(PermissionError):
        brain.submit_alpha("abc")


def test_request_caps_retry_sleep_at_max_wait(settings, monkeypatch):
    elapsed = 0.0
    sleeps = []
    requests = []

    def respond(request):
        nonlocal elapsed
        requests.append(request)
        elapsed += 0.125
        return httpx.Response(200, headers={"Retry-After": "1.0"})

    def sleep(delay):
        nonlocal elapsed
        sleeps.append(delay)
        elapsed += delay

    brain = BrainClient(settings, transport=httpx.MockTransport(respond))
    clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep)
    monkeypatch.setattr("ace_lab.quant.brain.time", clock)
    try:
        with pytest.raises(TimeoutError, match="BRAIN request timed out after 0.5s"):
            brain._request("GET", "/alphas/A/correlations/prod", max_wait=0.5)
    finally:
        brain.close()

    assert len(requests) == 1
    assert sleeps == [0.375]
    assert elapsed == 0.5


def test_session_verification(tmp_path: Path):
    warmed = []

    def respond(request: httpx.Request):
        if request.method == "OPTIONS":
            warmed.append(True)
            return httpx.Response(200, json={"records": [{"region": "USA"}]})
        if request.method == "POST" and request.url.path == "/authentication":
            return httpx.Response(401, headers={"Location": "/authentication/verify"})
        return httpx.Response(
            201 if request.method == "POST" else 200,
            headers={"Set-Cookie": "mock=fixture; Path=/; Secure"},
            json={"user": {"id": "example"}, "token": {"expiry": 600}},
        )

    def client():
        return BrainClient(Settings(home=tmp_path), transport=httpx.MockTransport(respond))

    first = client()
    ticket = first.begin_login("sample@example.invalid", "fixture")
    assert ticket["state"] == "biometrics" and first.verified_identity() is None
    assert first.complete_login(ticket["ticket_id"])["ok"]
    assert first.verified_identity()["regions"] == ["USA"]
    first.close()
    restored = client()
    assert restored.verified_identity() is None
    for _ in range(2):
        assert restored.session_status(passive=False)["ok"]
        assert restored.verified_identity()["account"] == "example"
    assert len(warmed) == 2
    restored.sign_out()
    assert not restored.session_status()["ok"] and restored.verified_identity() is None


def test_request_scales_polling_attempts_for_max_wait(tmp_path: Path, monkeypatch):
    import ace_lab.quant.brain as brain_mod

    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 260:
            return httpx.Response(200, headers={"Retry-After": "1.0"})
        return httpx.Response(200, json={"alpha_max_prod_corr": 0.42})

    monkeypatch.setattr(brain_mod, "_sleep", lambda _delay, _cancel=None: None)
    brain = BrainClient(Settings(home=tmp_path / ".ace-lab"), transport=httpx.MockTransport(handler))
    try:
        res = brain.get_prod_corr("A1", max_wait=360.0)
        assert res == {"alpha_max_prod_corr": 0.42}
        assert calls == 261
    finally:
        brain.close()
