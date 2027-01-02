from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest
from ace_lab.quant.alpha_store import STATUSES, AlphaStore
from ace_lab.quant.brain import BrainClient, SessionExpired
from ace_lab.quant.db import QuantDB
from ace_lab.quant.simulate import SimulationService


@pytest.fixture
def sim(tmp_path):
    brain = Mock(spec=BrainClient)
    brain.verified_identity.return_value = {"account": "U"}
    return SimulationService(QuantDB(tmp_path / "sync.db"), brain, Mock(), Mock(), Mock())


def page(status, offset, **kwargs):
    return {"count": 2, "results": [{"id": f"{status}{offset}", "dateCreated": "2026-01-02T00:00:00Z",
                                     "regular": "rank(close)"}]}


def test_pages_overlap_and_duplicates(sim):
    sim.brain.list_user_alphas.side_effect = page
    for _ in range(2):
        assert sim.sync_incremental(page_size=1)["count"] == 6
        assert AlphaStore(sim.db).query("U")["total"] == 6
    calls = sim.brain.list_user_alphas.call_args_list
    assert [(c.kwargs["status"], c.kwargs["offset"]) for c in calls[:6]] == [
        (s, i) for s in STATUSES for i in (0, 1)]
    assert datetime.fromisoformat(calls[6].kwargs["cutoff_iso"]).timestamp() == (
        datetime.fromisoformat("2026-01-01T23:00:00Z").timestamp())
    assert calls[7].kwargs["cutoff_iso"] == calls[6].kwargs["cutoff_iso"]


@pytest.mark.parametrize("target", ["SUBMITTED", "ACTIVE"])
def test_incremental_finds_old_transition_without_moving_creation_watermark(sim, target):
    store = AlphaStore(sim.db)
    store.upsert("U", {"id": "old", "status": "UNSUBMITTED", "regular": "rank(close)",
                       "dateCreated": "2025-01-01T00:00:00Z"}, source="simulation")
    recent = {"id": "new", "dateCreated": "2026-01-01T00:00:00Z"}
    sim.brain.list_user_alphas.return_value = {"results": [recent], "count": 1}
    sim.sync_incremental(statuses=[target])

    def listing(cutoff_iso, **kwargs):
        if cutoff_iso:
            return {"results": [], "count": 0}
        return {"results": [{"id": "old", "dateCreated": "2025-01-01T00:00:00Z"}], "count": 10}

    sim.brain.list_user_alphas.reset_mock()
    sim.brain.list_user_alphas.side_effect = listing
    sim.sync_incremental(statuses=[target], page_size=1)
    assert store.dossier("U", "old")["status"] == target
    assert store.dossier("U", "old")["formula"] == "rank(close)"
    calls = sim.brain.list_user_alphas.call_args_list
    assert len(calls) == 2 and calls[0].kwargs["cutoff_iso"] and calls[1].kwargs["offset"] == 0
    sim.sync_incremental(statuses=[target], page_size=1)
    assert calls[2].kwargs["cutoff_iso"] == calls[0].kwargs["cutoff_iso"]
    assert calls[3].kwargs["offset"] == 1


def test_auth_checkpoint_and_cancel(sim):
    sim.brain.list_user_alphas.side_effect = [page("ACTIVE", 0), SessionExpired("expired")]
    with pytest.raises(SessionExpired):
        sim.sync_incremental(statuses=["ACTIVE"], page_size=1)
    with sim.db.connect() as conn:
        state = dict(conn.execute("SELECT * FROM alpha_sync_state").fetchone())
        assert state["last_error"] == "WAITING_AUTH" and state["synced_count"] == 1
    sim.brain.list_user_alphas.side_effect = page
    assert sim.sync_incremental(statuses=["ACTIVE"], page_size=1)["count"] == 1
    assert sim.brain.list_user_alphas.call_args.kwargs["offset"] == 1
    assert sim.sync_incremental(should_cancel=lambda: True)["cancelled"]
    assert AlphaStore(sim.db).query("U")["total"] == 2


def test_retry_and_unsupported(sim, monkeypatch):
    sleep = Mock()
    monkeypatch.setattr("ace_lab.quant.simulate._sleep", sleep)

    def error(code):
        req = httpx.Request("GET", "https://example.invalid")
        return httpx.HTTPStatusError("test", request=req,
                                     response=httpx.Response(code, headers={"Retry-After": "3"}, request=req))

    sim.brain.list_user_alphas.side_effect = [error(400), error(429), {"results": [{"id": "A"}]}]
    result = sim.sync_incremental(statuses=["SUBMITTED", "ACTIVE"])
    assert result["unsupported"] == ["SUBMITTED"] and result["count"] == 1
    assert sleep.call_args.args[0] == 3
    assert AlphaStore(sim.db).query("U", status="ACTIVE")["total"] == 1


def test_duplicate_cancel_and_atomic_rollback(sim):
    sim.brain.list_user_alphas.return_value = {"results": [{"id": "A"}, {"id": "A"}], "count": 5}
    cancelled = False

    def stop(**kwargs):
        nonlocal cancelled
        cancelled = True

    result = sim.sync_incremental(statuses=["ACTIVE"], progress=stop, should_cancel=lambda: cancelled)
    assert result["cancelled"] and result["count"] == 1
    sim.brain.list_user_alphas.return_value = {"results": [{"id": "B"}, {}], "count": 5}
    with pytest.raises(ValueError, match="Missing alpha ID"):
        sim.sync_incremental(statuses=["ACTIVE"])
    assert AlphaStore(sim.db).query("U")["total"] == 1
    sim.brain.list_user_alphas.return_value = {"results": [{"id": "B"}], "count": 3}
    sim.sync_incremental(statuses=["ACTIVE"])
    assert sim.brain.list_user_alphas.call_args.kwargs["offset"] == 2


def test_owner_switch_discards_page(sim):
    sim.brain.verified_identity.side_effect = [{"account": "U"}, {"account": "U"}, {"account": "V"}]
    sim.brain.list_user_alphas.return_value = {"results": [{"id": "A"}]}
    with pytest.raises(SessionExpired):
        sim.sync_incremental()
    assert not AlphaStore(sim.db).query("U")["total"]
