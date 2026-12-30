"""Offline multi-simulation packing, adaptive dispatch and caller regressions."""

import json
import threading
from collections import Counter
from concurrent.futures import CancelledError
from types import SimpleNamespace

import httpx
import pytest
from ace_lab.config import Settings
from ace_lab.quant import brain
from ace_lab.quant.brain import BrainClient, SessionExpired
from ace_lab.quant.router import QuantEngine
from fastapi.testclient import TestClient


def expressions(count):
    return [f"rank(close + {i})" for i in range(count)]


class FakeBrain:
    """Use POST and child indices as IDs so simultaneous submissions never collide."""

    def __init__(self):
        self.lock = threading.Lock()
        self.posts = []
        self.active = self.peak = 0
        self.on_post = None
        self.threads = set()

    @property
    def sizes(self):
        return [len(post) for post in self.posts]

    def __call__(self, request):
        if request.method == "POST":
            assert request.url.path == "/simulations"
            data = json.loads(request.content)
            rows = data if isinstance(data, list) else [data]
            with self.lock:
                index = len(self.posts)
                self.posts.append(rows)
                self.active += 1
                active = self.active
                self.peak = max(self.peak, active)
                self.threads.add(threading.current_thread())
            try:
                if self.on_post:
                    response = self.on_post(index, active)
                    if response is not None:
                        return response
                return httpx.Response(201, headers={"Location": f"/parents/{index}"})
            finally:
                with self.lock:
                    self.active -= 1
        assert request.method == "GET"
        _, kind, key = request.url.path.split("/")
        if kind == "parents":
            children = [f"{key}-{i}" for i in range(len(self.posts[int(key)]))]
            return httpx.Response(200, json={"children": children})
        index, i = map(int, key.split("-"))
        batch = self.posts[index]
        row = batch[i]
        if kind == "alphas":
            return httpx.Response(200, json={"id": key, **row})
        assert kind == "simulations"
        if row["regular"] == "bad":
            return httpx.Response(200, json={"status": "ERROR", "message": "invalid"})
        if any(r["regular"] == "bad" for r in batch) or (
            len(batch) > 1 and any(r["regular"] == "split" for r in batch)
        ):
            return httpx.Response(200, json={"status": "CANCELLED"})
        return httpx.Response(200, json={"alpha": key})


@pytest.fixture
def fake():
    return FakeBrain()


@pytest.fixture
def client(settings, fake):
    api = BrainClient(settings, transport=httpx.MockTransport(fake))
    try:
        yield api
    finally:
        api.close()


def test_pack_matching_settings_before_chunking(client, fake):
    settings = {"region": "USA", "delay": 1}
    items = client.simulate_groups_detailed(
        [
            (settings, [" ", " same ", "b", "c", "d"]),
            ({}, []),
            ({"delay": 1, "region": "USA"}, ["same", "f", "g", "h", "i", "j"]),
        ]
    )
    assert fake.sizes == [10]
    assert [i["group_index"] for i in items] == [0] * 4 + [2] * 6
    assert [i["expression"] for i in items if i["expression"] == "same"] == ["same"] * 2
    assert all(
        set(i) == {"ok", "expression", "alpha_id", "error", "raw", "group_index"} for i in items
    )


def test_cross_scope_concurrency_and_progress(client, fake):
    barrier = threading.Barrier(3, timeout=3)

    def synchronize(*_):
        barrier.wait()

    fake.on_post = synchronize
    regions = ["USA", "HKG", "TWN"]
    exprs = expressions(10)
    progress = []
    items = client.simulate_groups_detailed(
        [({"region": r}, exprs) for r in regions],
        on_item=lambda item, done, total: progress.append((item, done, total)),
    )
    assert fake.peak == 3 and fake.sizes == [10] * 3
    assert progress == [(item, n, 30) for n, item in enumerate(items, 1)]
    assert len(items) == 30
    assert {(i["group_index"], i["expression"]) for i in items} == {
        (g, expr) for g in range(3) for expr in exprs
    }
    for item in items:
        assert item["ok"] and item["raw"]["regular"] == item["expression"]
        assert item["raw"]["settings"]["region"] == regions[item["group_index"]]


@pytest.mark.parametrize(("status", "delay"), [(429, 0.01), (503, 7)])
def test_throttle_releases_slot_and_retries_full_chunk(client, fake, monkeypatch, status, delay):
    throttled = threading.Event()
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(brain, "time", SimpleNamespace(monotonic=lambda: clock.now))
    rate_limit = brain._SimQueue.on_rate_limit
    success = brain._SimQueue.on_success
    limits = []

    def backoff(queue, chunk, wait):
        with queue.condition:
            rate_limit(queue, chunk, wait)
            assert queue.limit == queue.in_flight == 2
            assert queue.cooldown_until == clock.now + max(delay, 2)
            clock.now = queue.cooldown_until
            throttled.set()

    def completed(queue):
        success(queue)
        limits.append(queue.limit)

    def post(index, active):
        if active > 2:
            return httpx.Response(status, headers={"Retry-After": str(delay)})
        if index < 2:
            assert throttled.wait(3)

    monkeypatch.setattr(brain._SimQueue, "on_rate_limit", backoff)
    monkeypatch.setattr(brain._SimQueue, "on_success", completed)
    fake.on_post = post
    items = client.simulate_batch_detailed(expressions(30), {}, concurrency=3)
    assert limits == [2, 3, 3]
    assert fake.sizes == [10] * 4 and fake.posts[2] == fake.posts[3]
    assert len(items) == 30 and all(i["ok"] for i in items)


def test_repeated_429_is_bounded_and_never_splits(client, fake, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(brain, "time", SimpleNamespace(monotonic=lambda: clock.now))
    waits = []

    def advance(timeout):
        assert 0 < timeout <= 0.25
        clock.now += timeout

    def reject(*_):
        waits.append(clock.now)
        return httpx.Response(429)

    queue = brain._SimQueue

    def fast_queue(chunks, max_slots):
        controller = queue(chunks, max_slots)
        controller.condition.wait = advance
        return controller

    monkeypatch.setattr(brain, "_SimQueue", fast_queue)
    fake.on_post = reject
    with pytest.raises(httpx.HTTPStatusError) as raised:
        client.simulate_batch_detailed(expressions(10), {})
    assert raised.value.response.status_code == 429
    assert fake.sizes == [10] * 20
    assert waits[:4] == [0, 2, 5, 9.5] and waits[-1] - waits[-2] == 30


@pytest.mark.parametrize(("concurrency", "slots"), [(None, 10), (100, 16)])
def test_dispatch_saturates_configured_window(client, fake, concurrency, slots):
    barrier = threading.Barrier(slots, timeout=5)

    def synchronize(index, active):
        if index < slots:
            barrier.wait()

    fake.on_post = synchronize
    items = client.simulate_batch_detailed(expressions(180), {}, concurrency=concurrency)
    assert len(items) == 180 and fake.peak == len(fake.threads) == slots
    assert fake.sizes == [10] * 18


def test_unhinted_503_is_fatal(client, fake):
    fake.on_post = lambda *_: httpx.Response(503)
    with pytest.raises(httpx.HTTPStatusError):
        client.simulate_batch_detailed(expressions(10), {})
    assert fake.sizes == [10]


def test_override_size_and_inline_largest_first(client, fake):
    client.simulate_groups_detailed(
        [({}, ["x"]), ({"region": "USA"}, expressions(10))],
        batch_size=4,
        concurrency=1,
    )
    assert fake.sizes == [4, 4, 2, 1]
    assert fake.threads == {threading.current_thread()}


def test_env_overrides_toml(tmp_path, monkeypatch, fake):
    (tmp_path / "lab.toml").write_text("sim_batch_size = 5\nsim_concurrency = 3\n")
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("ACE_LAB_SIM_BATCH_SIZE", raising=False)
    monkeypatch.delenv("ACE_LAB_SIM_CONCURRENCY", raising=False)
    config = Settings.from_env()
    assert (config.sim_batch_size, config.sim_concurrency) == (5, 3)
    monkeypatch.setenv("ACE_LAB_SIM_BATCH_SIZE", "4")
    monkeypatch.setenv("ACE_LAB_SIM_CONCURRENCY", "1")
    api = BrainClient(Settings.from_env(), transport=httpx.MockTransport(fake))
    try:
        api.simulate_expressions(expressions(10), {})
        assert fake.sizes == [4, 4, 2] and fake.threads == {threading.current_thread()}
    finally:
        api.close()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("sim_batch_size", 0),
        ("sim_batch_size", 11),
        ("sim_concurrency", 0),
        ("sim_concurrency", 17),
    ],
)
def test_config_bounds(name, value):
    with pytest.raises(ValueError, match=name):
        Settings(**{name: value})


@pytest.mark.parametrize("concurrency", [1, 3])
def test_poison_and_unattributed_cancellations_drain(client, fake, concurrency):
    exprs = expressions(30)
    exprs[0], exprs[10] = "bad", "split"
    if concurrency == 3:
        barrier = threading.Barrier(3, timeout=3)

        def synchronize(index, active):
            if index < 3:
                barrier.wait()

        fake.on_post = synchronize
    items = client.simulate_batch_detailed(exprs, {}, concurrency=concurrency)
    assert Counter(i["expression"] for i in items) == Counter(exprs)
    assert [(i["expression"], i["error"]) for i in items if not i["ok"]] == [("bad", "invalid")]
    assert fake.peak == concurrency
    assert sum(r["regular"] == "bad" for post in fake.posts for r in post) == 1
    assert 9 in fake.sizes and 5 in fake.sizes and 1 in fake.sizes


@pytest.mark.parametrize("error", [SessionExpired, CancelledError])
def test_abort_siblings_in_backoff(client, fake, error):
    stop = threading.Event()
    barrier = threading.Barrier(3, timeout=3)

    def post(index, active):
        barrier.wait()
        if index == 0:
            if error is SessionExpired:
                return httpx.Response(401)
            stop.set()
        return httpx.Response(429, headers={"Retry-After": "30"})

    fake.on_post = post
    with pytest.raises(error):
        client.simulate_batch_detailed(
            expressions(60), {}, concurrency=3, should_cancel=stop.is_set
        )
    assert fake.sizes == [10] * 3
    assert not any(t.is_alive() for t in fake.threads)


def test_simulate_expressions_reports_only_successes(client):
    progress = []
    with pytest.raises(RuntimeError, match="BRAIN simulation failed"):
        client.simulate_expressions(
            ["bad", "ok"],
            {},
            progress=lambda done, total: progress.append((done, total)),
        )
    assert len(progress) == 1 and progress[0][1] == 2


@pytest.fixture
def engine(settings, fake):
    quant = QuantEngine(settings, brain_transport=httpx.MockTransport(fake))
    try:
        yield quant
    finally:
        quant.close()


def finished_job(engine, receipt):
    engine.jobs.close()
    job = engine.jobs.get(receipt["job_id"])
    assert job["status"] == "COMPLETED", job
    return json.loads(job["result_json"])


def test_quick_endpoint_over_fifty_and_overrides(engine, fake):
    with engine.db.connect() as conn:
        conn.execute(
            "INSERT INTO catalog_field_concepts(field_id, dataset_id, description, type, "
            "prefix, nature, first_seen, last_seen) VALUES ('close','pv1','','MATRIX','','',0,0)"
        )
    with TestClient(engine.app) as api:
        assert (
            api.post("/api/simulate/quick", json={"expressions": expressions(201)}).status_code
            == 400
        )
        response = api.post(
            "/api/simulate/quick",
            json={
                "expressions": expressions(60),
                "batch_size": 4,
                "concurrency": 1,
            },
        )
        assert response.status_code == 200, response.text
        assert finished_job(engine, response.json())["count"] == 60
    assert fake.sizes == [4] * 15 and len(fake.threads) == 1


@pytest.mark.parametrize(
    ("overrides", "sizes"), [({}, [10]), ({"batch_size": 4, "concurrency": 1}, [4, 4, 2])]
)
def test_batch_service_packs_normalized_settings(engine, fake, overrides, sizes):
    exprs = expressions(10)
    receipt = engine.sim.batch_simulate(
        {
            "batches": [
                {"expressions": exprs[:4]},
                None,
                {"settings": {"region": "usa"}, "expressions": exprs[4:]},
            ],
            **overrides,
        }
    )
    assert finished_job(engine, receipt)["count"] == 10
    assert fake.sizes == sizes and len(fake.threads) == 1


def test_master_regular_dispatches_scopes_together_with_policy(engine, fake):
    barrier = threading.Barrier(3, timeout=3)

    def synchronize(*_):
        barrier.wait()

    fake.on_post = synchronize
    master = engine.master_regular
    rid = master.create_run(
        "dispatch",
        {
            "scopes": [{"region": r} for r in ("USA", "HKG", "TWN")],
            "policy": {"batch_size": 4, "concurrency": 3},
            "send_cap": 24,
        },
    )["id"]
    master.stage_candidates(rid, {"expressions": expressions(8)})
    result = finished_job(engine, master.control("start", rid, {}))
    assert result["count"] == 24 and fake.sizes == [4] * 6 and fake.peak == 3
    for row in master.list_evaluations(rid)["items"]:
        index, i = map(int, row["alpha_id"].split("-"))
        sent = fake.posts[index][i]
        assert (row["expression"], row["region"]) == (sent["regular"], sent["settings"]["region"])
