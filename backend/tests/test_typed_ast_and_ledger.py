"""Offline Phase 2 contracts, using the live worker's mock BRAIN transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

import httpx
import pytest
from ace_lab.orchestrator.missions import MISSION_BLUEPRINTS
from ace_lab.quant.db import QuantDB
from ace_lab.quant.evolution import MapElitesArchive, ThompsonBandit, TPEConfigurator, rescue_tuner
from ace_lab.quant.fastexpr import validate_expression
from ace_lab.quant.formula_search import VNS, ASTPathRelinker, FormulaSpec
from ace_lab.quant.router import QuantEngine
from ace_lab.quant.trial_ledger import TrialLedger, canonical_settings_hash
from ace_lab.quant.typed_ast import (
    ConstNode,
    FieldNode,
    OpNode,
    ast_datasets,
    ast_from_dict,
    ast_op_count,
    ast_to_dict,
    ast_to_fastexpr,
    canonical_ast_hash,
    core_hash,
    family_signature,
    group_key,
    matrix,
    parse_fastexpr_to_ast,
    walk,
)
from test_master_regular_live_worker import FakeBrain, _wait

FIELDS = {
    "x": "MATRIX",
    "y": "MATRIX",
    "z": "MATRIX",
    "v": "VECTOR",
    "firm_market_value": "MATRIX",
    "classification": "GROUP",
}
META = {k: {"type": v, "dataset_id": "d"} for k, v in FIELDS.items()}
A = {"region": "HKG", "neutralization": "INDUSTRY", "decay": 8}
B = {**A, "neutralization": "STATISTICAL", "decay": 6}


@pytest.fixture
def lab(settings):
    fake = FakeBrain()
    engine = QuantEngine(settings, brain_transport=httpx.MockTransport(fake))
    with engine.db.connect() as conn:
        conn.executemany(
            "INSERT INTO catalog_field_concepts(field_id,dataset_id,type) VALUES (?,?,?)",
            [(k, "d", v) for k, v in FIELDS.items()] + [("busy", "over", "MATRIX")],
        )
        conn.executemany(
            """
            INSERT INTO catalog_field_availability(field_id,instrument,region,delay,universe,coverage,is_virgin)
            VALUES (?,'EQUITY',?,1,'TOP3000',.9,?)
        """,
            [(f, r, int(f == "v")) for f in (*FIELDS, "busy") for r in ("USA", "TWN", "HKG")],
        )
        conn.executemany(
            """
            INSERT INTO catalog_dataset_availability(dataset_id,instrument,region,delay,universe,coverage,alpha_count)
            VALUES (?,'EQUITY',?,1,'TOP3000',.9,?)
        """,
            [(d, r, n) for r in ("USA", "TWN", "HKG") for d, n in (("d", 12), ("over", 601))],
        )
    try:
        yield engine, engine.master_regular, fake
    finally:
        engine.close()


def test_units_and_serialization():
    v = FieldNode("v", "VECTOR", "d")
    with pytest.raises(FrozenInstanceError):
        v.name = "x"
    for name in ("mdl68_mktcap", "firm_market_value", "float_market_cap"):
        size = FieldNode(name, "MATRIX", "d")
        key = group_key(size, 22)
        assert key.unit == "GROUP"
        assert ast_to_fastexpr(key) == f"bucket(rank(ts_backfill({name}, 22)), range='0,1,0.2')"
        node = OpNode("group_rank", (matrix(v), key))
        assert ast_op_count(node) == 5 and ast_datasets(node) == {"d"}
        assert ast_from_dict(json.loads(json.dumps(ast_to_dict(node)))) == node
        expr = ast_to_fastexpr(node)
        assert validate_expression(expr)["ok"]
        assert parse_fastexpr_to_ast(expr, {**META, name: size}) == node
    assert ast_to_fastexpr(group_key(FieldNode("g", "GROUP"))) == "densify(g)"
    for invalid in (
        "ts_ir(x, 10)",
        "rank(v)",
        "vec_sum(x)",
        "densify(x)",
        "densify(firm_market_value)",
        "ts_backfill(ts_backfill(x, 5), 10)",
        "group_rank(x, y)",
        "ts_mean(x, y)",
        "vec_avg(vec_avg(v))",
    ):
        assert parse_fastexpr_to_ast(invalid, META) is None
    with pytest.raises(ValueError):
        OpNode("ts_ir", (v, ConstNode(5)))


@pytest.mark.parametrize("op", ["add", "multiply", "max", "min", "+", "*"])
def test_identity(op):
    def pair(a, b):
        return f"{a} {op} {b}" if len(op) == 1 else f"{op}({a}, {b})"

    a = pair("(x)", "ts_mean(y,10.0)")
    b = pair("ts_mean( y, 1e1 )", "x")
    assert (
        canonical_ast_hash(a)
        == canonical_ast_hash(b)
        == canonical_ast_hash(parse_fastexpr_to_ast(a, META))
    )
    assert core_hash(a) == core_hash(a.replace("10.0", "22"))
    assert family_signature(a) == family_signature(a.replace("(x)", "(z)"))


def test_order_grouping_and_flags():
    for x, y in [
        ("x-y", "y-x"),
        ("x/y", "y/x"),
        ("x", "-x"),
        ("x+(y+z)", "(x+y)+z"),
        ("add(x,y,filter=true)", "add(y,x,filter=false)"),
        ("rank(x)", "rank(y)"),
    ]:
        assert canonical_ast_hash(x) != canonical_ast_hash(y)
    assert canonical_ast_hash("bad @ x") == canonical_ast_hash("bad@x")


def test_atomic_claim_history_and_effective_settings(tmp_path):
    db = QuantDB(tmp_path / "q.db")
    ledger = TrialLedger(db)
    norm = {"region": "hkg", "neutralizations": ["industry"], "decay": "8", "truncation": "0.08"}
    assert canonical_settings_hash(norm) == canonical_settings_hash(A)
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO sim_results(alpha_owner,alpha_id,expression,region,delay,configuration_json)
                        VALUES ('me','old','rank(x)','HKG',1,?)""",
            (json.dumps(A),),
        )
    assert ledger.seed_from_history("other") == 0
    assert ledger.seed_from_history() == 1 and ledger.seed_from_history() == 0
    assert ledger.lookup_cached("me", "regular", "rank((x))", norm)["alpha_id"] == "old"
    assert not ledger.exists("me", "REGULAR", "rank(x)", B)
    assert not ledger.exists("other", "REGULAR", "rank(x)", norm)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: ledger.claim("me", "regular", "rank(x)", B), range(16)))
    assert sum(r[0] for r in results) == 1
    assert len({r[1]["id"] for r in results}) == 1
    ledger.record_result(results[0][1]["id"], "PASS", "new")
    reopened = TrialLedger(QuantDB(db.path))
    assert (
        reopened.lookup_cached("me", "REGULAR", canonical_ast_hash("rank(x)"), B)["alpha_id"]
        == "new"
    )


def test_pre_dispatch_cross_service_and_scope_guard(lab):
    q, mr, fake = lab
    expr = "add(ts_mean(x,10),multiply(y,z))"
    alias = "add( multiply(z, (y)), ts_mean((x), 10.0))"
    run = mr.create_run("r", {"region": "HKG", "settings": A})
    staged = mr.stage_candidates(run["id"], {"expressions": [expr, alias]})
    assert staged["staged_count"] == staged["skipped_duplicates"] == 1
    other = mr.create_run("o", {"region": "HKG", "settings": A})
    assert mr.stage_candidates(other["id"], {"expressions": [alias]})["staged"] == 0
    assert _wait(q, q.sim.quick_simulate([alias, expr], A))["skipped_duplicates"] == 1
    assert len(fake.posts) == 1
    result = _wait(q, mr.control("start", run["id"], {}))
    assert result["count"] == result["send_used"] == 0 and result["skipped_duplicates"] == 1
    assert _wait(q, q.sim.quick_simulate([expr], A))["cached"][0]["alpha_id"]
    result = _wait(q, q.sim.batch_simulate({"batches": [{"expressions": [expr], "settings": A}]}))
    assert result["skipped_duplicates"] == 1 and len(fake.posts) == 1
    result = _wait(
        q,
        q.sim.batch_simulate(
            {
                "batches": [
                    {"expressions": [expr], "settings": s} for s in (B, {**A, "region": "TWN"})
                ]
            }
        ),
    )
    assert result["count"] == 2 and len(fake.posts) == 3
    assert _wait(q, q.sim.quick_simulate([expr], A, allow_duplicates=True))["count"] == 1


def test_historical_result_never_posted(lab):
    q, mr, fake = lab
    with q.db.connect() as conn:
        conn.execute(
            """INSERT INTO sim_results(alpha_id,expression,region,delay,configuration_json)
                        VALUES ('old','rank(x)','HKG',1,?)""",
            (json.dumps(A),),
        )
    run = mr.create_run("r", {"region": "HKG", "settings": A})
    assert mr.stage_candidates(run["id"], {"expressions": ["rank((x))"]})["skipped_duplicates"] == 1
    assert _wait(q, q.sim.quick_simulate(["rank(x)"], A))["count"] == 0
    assert not fake.posts


@pytest.mark.parametrize(
    "strategy,max_ops",
    [("forge", 6), ("ortho_inner_rank", 5), ("composite", 18), ("group_neutral", 6)],
)
def test_catalog_generation(lab, strategy, max_ops):
    _q, mr, fake = lab
    rid = mr.create_run("r", {})["id"]
    spec = {"strategy": strategy, "max_ops": max_ops, "count": 30, "seed": 4}
    result = mr.feed(rid, {"dataset_ids": [], "field_ids": [], "spec": spec})
    assert result["staged_count"] == 30 and result["by_strategy"] == {strategy: 30}
    assert result["by_dataset"] == {"d": 30} and sum(result["by_family"].values()) == 30
    for row in result["items"]:
        expr = row["expression"]
        node = ast_from_dict(row["ast"])
        assert validate_expression(expr)["ok"] and parse_fastexpr_to_ast(expr, META)
        assert ast_op_count(node) == row["op_count"] <= max_ops
        assert ast_datasets(node) == {"d"} and canonical_ast_hash(expr) == row["canonical_ast_hash"]
        assert not any(op in expr for op in ("ts_ir", "vec_std_dev", "ts_backfill(ts_backfill("))
        if strategy == "ortho_inner_rank":
            assert row["op_count"] == 5 and "ts_backfill" not in expr
            assert node.op in ("+", "-") and node.left.op == node.right.op == "rank"
        if strategy == "composite":
            assert (
                expr.startswith("add(") and "filter=true" in expr and expr.count("subtract(") >= 2
            )
    if strategy == "group_neutral":
        assert any(
            "bucket(rank(ts_backfill(firm_market_value" in r["expression"] for r in result["items"]
        )
    again = mr.feed(rid, {"spec": spec, "preview": True})
    assert again["skipped_duplicates"] >= 30
    assert set(again["expressions"]).isdisjoint(r["expression"] for r in result["items"])
    assert not fake.posts and mr.get_run(rid)["candidate_count"] == 30


@pytest.mark.parametrize("strategy,max_ops", [("composite", 18), ("ortho_inner_rank", 6)])
def test_seed_rotation_and_windows(lab, strategy, max_ops):
    _, mr, _ = lab
    rid = mr.create_run("rotation", {})["id"]
    spec = {"strategy": strategy, "seed": 4, "max_ops": max_ops, "count": 30}
    payload = {"spec": spec, "preview": True}
    result = mr.feed(rid, payload)
    assert result["expressions"] == mr.feed(rid, payload)["expressions"]
    nodes = [ast_from_dict(row["ast"]) for row in result["items"]]
    assert len(nodes) == 30
    subsets = {frozenset(n.name for n in walk(node) if isinstance(n, FieldNode)) for node in nodes}
    assert len(subsets) >= 8
    parts = [n for node in nodes for n in walk(node) if isinstance(n, OpNode)]
    time_ops = [n for n in parts if n.op.startswith("ts_")]
    assert len({n.op for n in time_ops}) >= 4
    assert {n.args[1].value for n in time_ops} <= set(FormulaSpec().windows)
    assert FormulaSpec().windows == (22, 44, 66, 88, 126, 176)
    reducers = {n.op for n in parts if n.op.startswith("vec_")}
    assert "vec_avg" in reducers and len(reducers) >= 3
    if strategy == "ortho_inner_rank":
        assert {n.op for n in nodes} == {"+", "-"}
    else:
        assert {len(n.args) for n in nodes} == {2, 3, 4}
        assert any("(-subtract(" in expr for expr in result["expressions"])

    short = mr.feed(rid, {**payload, "spec": {**spec, "windows": [5, 10]}})
    assert {n.args[1].value for n in _time_nodes(short)} == {5, 10}


def _time_nodes(result):
    return [
        n
        for row in result["items"]
        for n in walk(ast_from_dict(row["ast"]))
        if isinstance(n, OpNode) and n.op.startswith("ts_")
    ]


@pytest.mark.parametrize("strategy", ["forge", "composite", "group_neutral", "ortho_inner_rank"])
def test_optional_backfill(lab, strategy):
    _, mr, _ = lab
    rid = mr.create_run("backfill", {})["id"]
    spec = {"strategy": strategy, "count": 30, "max_ops": 24, "use_backfill": True, "seed": 4}
    result = mr.feed(rid, {"preview": True, "spec": spec})
    assert len(result["items"]) == 30
    assert all("ts_backfill(ts_backfill(" not in expr for expr in result["expressions"])
    fills = [n for n in _time_nodes(result) if n.op == "ts_backfill"]
    if strategy == "ortho_inner_rank":
        assert not fills
    else:
        assert {n.args[1].value for n in fills} == {22, 44, 63}
        assert all(n.args[0].unit == "MATRIX" for n in fills)
        assert any(isinstance(n.args[0], FieldNode) for n in fills)


def test_composite_rotates_sizes_and_backfill_across_datasets(lab):
    q, mr, _ = lab
    extra = [f"ds_{i}" for i in range(12)]
    with q.db.connect() as conn:
        for ds in extra:
            fields = [f"{ds}_f{k}" for k in range(5)]
            conn.executemany(
                "INSERT INTO catalog_field_concepts(field_id,dataset_id,type) VALUES (?,?,'MATRIX')",
                [(f, ds) for f in fields],
            )
            conn.executemany(
                """
                INSERT INTO catalog_field_availability(field_id,instrument,region,delay,universe,coverage)
                VALUES (?,'EQUITY','USA',1,'TOP3000',.9)
                """,
                [(f,) for f in fields],
            )
    rid = mr.create_run("multi_ds_rot", {})["id"]
    spec = {
        "strategy": "composite",
        "dataset_ids": extra,
        "count": 12,
        "max_ops": 24,
        "min_fields": 2,
        "max_fields": 4,
        "use_backfill": True,
        "underutilized_only": False,
        "seed": 11,
    }
    result = mr.feed(rid, {"preview": True, "spec": spec})
    nodes = [ast_from_dict(row["ast"]) for row in result["items"]]
    assert len(nodes) == 12
    assert {len(n.args) for n in nodes} == {2, 3, 4}
    fills = [n.args[1].value for n in _time_nodes(result) if n.op == "ts_backfill"]
    assert set(fills) == {22, 44, 63}
    starts = {
        next(n.name for n in walk(node) if isinstance(n, FieldNode)).split("_")[-1] for node in nodes
    }
    assert len(starts) >= 3


def test_master_run_send_cap_defaults(lab):
    _, mr, _ = lab
    scopes = [{"region": region} for region in ("USA", "TWN", "HKG", "EUR", "GLB", "ASI")]
    assert mr.create_run("default", {})["send_cap"] == 100
    assert mr.create_run("three", {"scopes": scopes[:3], "send_cap": None})["send_cap"] == 300
    assert mr.create_run("six", {"scopes": scopes})["send_cap"] == 500
    assert mr.create_run("explicit", {"scopes": scopes, "send_cap": 12})["send_cap"] == 12


def test_master_mission_send_cap_defaults():
    caps = {blueprint["id"]: blueprint["default_send_cap"] for blueprint in MISSION_BLUEPRINTS}
    for mission_id in ("power_pool_hunt", "regular_evolve", "atom_single_dataset", "rescue_and_tune"):
        assert caps[mission_id] >= 100 and caps[mission_id] % 10 == 0


def test_defaults_and_filters(lab):
    q, mr, fake = lab
    rid = mr.create_run("r", {})["id"]
    assert FormulaSpec.from_dict({}).count == 100
    assert FormulaSpec.from_dict({"max_new_trials": 999}).count == 500
    assert FormulaSpec(count=-1).count == 1
    for invalid in (
        {"max_ops": 33},
        {"windows": []},
        {"strategy": "llm"},
        {"field_novelty": "bad"},
        {"use_backfill": "yes"},
    ):
        with pytest.raises(ValueError):
            FormulaSpec.from_dict(invalid)
    assert len(mr.feed(rid, {"preview": True})["items"]) == 100
    data = mr.feed(
        rid,
        {
            "preview": True,
            "spec": {
                "strategy": "forge",
                "field_novelty": "platform_virgin",
                "allowed_operators": ["rank", "vec_sum"],
                "max_ops": 2,
            },
        },
    )
    assert data["expressions"] == ["rank(vec_sum(v))"]
    q.sim.ledger.claim("local", "REGULAR", "rank(x)", {})
    filtered = mr.feed(
        rid,
        {
            "spec": {
                "field_novelty": "locally_untested",
                "field_ids": ["x", "y"],
                "exclude_field_ids": ["y"],
            }
        },
    )
    assert filtered["items"] == []
    full = mr.feed(rid, {"spec": {"max_new_trials": 200, "seed": 3}})
    assert full["staged_count"] == 200 and not fake.posts


def test_relink_and_neighborhoods():
    a = parse_fastexpr_to_ast("rank(ts_backfill(x, 22))", META)
    b = parse_fastexpr_to_ast("rank(ts_mean(y, 5))", META)
    moves = {ast_to_fastexpr(n) for n in ASTPathRelinker((5, 22, 66)).relink(a, b)}
    assert {
        "rank(x)",
        "rank(ts_zscore(x, 66))",
        "rank(ts_backfill(y, 22))",
        "rank(ts_mean(x, 5))",
    } <= moves
    neighbors = {
        ast_to_fastexpr(n)
        for n in VNS((5, 10, 22)).neighbors(
            b, [FieldNode("z", "MATRIX", "d")], turnover=0.21, sharpe=-1.2
        )
    }
    assert {
        "rank(ts_mean(y, 10))",
        "rank(ts_delta(y, 5))",
        "rank(ts_mean(z, 5))",
        "hump(rank(ts_mean(y, 5)))",
        "(-rank(ts_mean(y, 5)))",
    } <= neighbors
    assert all(validate_expression(x)["ok"] for x in moves | neighbors)


def _record_parents(q, mr, rid, expressions):
    assert mr.stage_candidates(rid, {"expressions": expressions})["staged_count"] == len(
        expressions
    )
    with q.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO mr_evaluations(owner,id,candidate_id,scope_id,trial_key,attempt_key,
                alpha_id,status,partition,metrics_json,checks_json,payload_hash,observed_at)
            SELECT owner,'eval-' || candidate_id,candidate_id,scope_id,'trial','attempt',
                NULL,'FAIL','FINAL','{"sharpe":1.1,"turnover":0.19}','[]','hash',1
            FROM mr_run_candidates WHERE run_id=?
            """,
            (rid,),
        )


@pytest.mark.parametrize("strategy", ["vns", "rescue_tuner", "tpe_tune", "path_relink"])
def test_evolution_respects_window_constraints(lab, strategy):
    q, mr, _ = lab
    rid = mr.create_run("evolve", {})["id"]
    _record_parents(q, mr, rid, ["rank(ts_mean(x, 5))", "rank(ts_backfill(y, lookback=10))"])
    windows = (44, 66, 88)
    spec = {"strategy": strategy, "windows": windows, "count": 10}
    result = mr.feed(rid, {"preview": True, "spec": spec})
    assert len(result["items"]) == 10
    found = {
        n.args[1].value if len(n.args) >= 2 else n.kwargs[0][1].value for n in _time_nodes(result)
    }
    assert found and found <= set(windows)
    if strategy in ("vns", "rescue_tuner"):
        assert result["expressions"][0].startswith("ts_decay_linear(")
        assert any(expr.startswith("ts_mean(rank(") for expr in result["expressions"])


def test_evolution_balances_datasets(lab):
    q, mr, _ = lab
    rid = mr.create_run("allocation", {})["id"]
    names = [f"model_{i}" for i in range(10)]
    with q.db.connect() as conn:
        conn.executemany(
            "INSERT INTO catalog_field_concepts(field_id,dataset_id,type) VALUES (?,?,'MATRIX')",
            [(name, name) for name in names],
        )
        conn.executemany(
            """
            INSERT INTO catalog_field_availability(field_id,instrument,region,delay,universe,coverage)
            VALUES (?,'EQUITY','USA',1,'TOP3000',.9)
            """,
            [(name,) for name in names],
        )
    _record_parents(q, mr, rid, [f"rank(ts_mean({name}, 22))" for name in names])
    result = mr.feed(rid, {"preview": True, "spec": {"strategy": "vns", "count": 100}})
    assert len(result["items"]) == 100
    assert set(result["by_dataset"]) == set(names)
    assert max(result["by_dataset"].values()) <= 20


def test_controllers():
    bandit = ThompsonBandit(["a", "b", "c"], seed=2)
    for _ in range(50):
        bandit.update("a", True)
    shares = bandit.allocate(100)
    assert sum(shares.values()) == 100 and shares["a"] == 50 and min(shares.values()) >= 5
    archive = MapElitesArchive()
    for i, (sharpe, corr) in enumerate(((2.1, 0.8), (1.6, 0.4), (0.5, 0.7))):
        archive.add(
            {
                "region": "HKG",
                "dataset_id": "d",
                "sharpe": sharpe,
                "prod_corr": corr,
                "turnover": i * 0.22,
                "family": str(i),
                "expression": str(i),
            }
        )
    assert archive.shape == (6, 5)
    a, b = archive.pole_pairs("HKG", "d")[0]
    assert a["sharpe"] == 2.1 and b["prod_corr"] == 0.4
    assert not archive.pole_pairs("TWN", "d")
    assert len(rescue_tuner([a, b, {"sharpe": -1.2}, {"sharpe": 0.9}])) == 3
    tuner = TPEConfigurator()
    assert tuner.rank()[:2] == [("INDUSTRY", 8, 0.08), ("STATISTICAL", 6, 0.08)]
    assert tuner.rank(seen=tuner.priors)[0] not in tuner.priors
    assert tuner.rank([{"sharpe": 2, "settings": B}])[0] == tuner.priors[1]


def test_refill_and_tune_real_scopes(lab):
    q, mr, fake = lab
    rid = mr.create_run(
        "r", {"send_cap": 4, "policy": {"auto_feed_spec": {"strategy": "forge", "count": 2}}}
    )["id"]
    assert _wait(q, mr.control("start", rid, {"expected_revision": 1}))["count"] == 2
    space = {"neutralizations": ["INDUSTRY"], "decays": [8], "truncations": [0.08]}
    tuned = mr.feed(rid, {"spec": {"strategy": "tpe_tune", "count": 2, "settings_space": space}})
    assert tuned["staged_count"] == 2
    assert _wait(q, mr.control("resume", rid, {}))["send_used"] == 4
    for post in fake.posts[1:]:
        for row in post if isinstance(post, list) else [post]:
            assert row["settings"]["neutralization"] == "INDUSTRY" and row["settings"]["decay"] == 8
    assert mr.get_run(rid)["candidate_count"] == 4


def test_master_only_history_and_cross_run_guard(lab):
    q, mr, fake = lab
    rid = mr.create_run("first", {"region": "HKG", "settings": A})["id"]
    mr.stage_candidates(rid, {"expressions": ["ts_mean(x, 10)"]})
    with q.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO mr_evaluations(owner,id,candidate_id,scope_id,trial_key,attempt_key,
                alpha_id,status,partition,metrics_json,checks_json,payload_hash,observed_at)
            SELECT owner,'ev',candidate_id,scope_id,'r1','try','old','PASS','FINAL','{}','[]','hash',1
            FROM mr_run_candidates WHERE run_id=?
        """,
            (rid,),
        )
    assert q.sim.ledger.seed_from_history("local") == 1
    expr = "ts_mean((x), 10.0)"
    assert q.sim.ledger.lookup_cached("local", "REGULAR", expr, A)["source"] == "mr_evaluations"
    other = mr.create_run("second", {"region": "HKG", "settings": A})["id"]
    assert mr.stage_candidates(other, {"expressions": [expr]})["skipped_duplicates"] == 1
    assert _wait(q, q.sim.quick_simulate([expr], A))["count"] == 0
    assert not fake.posts


def test_resume_refill_respects_remaining_budget(lab):
    q, mr, fake = lab
    rid = mr.create_run("refill", {"send_cap": 3, "policy": {"auto_feed_spec": {"count": 2}}})["id"]
    assert _wait(q, mr.control("start", rid, {}))["count"] == 2
    assert _wait(q, mr.control("resume", rid, {}))["count"] == 1
    assert _wait(q, mr.control("resume", rid, {}))["count"] == 0
    assert len(fake.alphas) == mr.get_run(rid)["candidate_count"] == 3


def test_multiscope_packing_and_generation_guard(lab):
    q, mr, _ = lab
    rid = mr.create_run("scopes", {"scopes": [{"region": "HKG"}, {"region": "TWN"}]})["id"]
    spec = {"seed": 42, "count": 20, "strategy": "forge"}
    q.sim.ledger.claim("local", "REGULAR", "rank(x)", {"region": "TWN"})
    result = mr.feed(rid, {"spec": spec, "field_ids": ["x", "y"]})
    rows = result["items"]
    assert len(rows) == 20 and result["skipped_duplicates"] == 1
    assert len({r["scope_id"] for r in rows[:10]}) == 1
    assert rows[0]["scope_id"] != rows[-1]["scope_id"]
    assert [r["settings"]["region"] for r in rows if r["expression"] == "rank(x)"] == ["HKG"]
    other = mr.create_run("other", {"region": "TWN"})["id"]
    again = mr.feed(other, {"spec": spec, "field_ids": ["x", "y"]})
    prior = {r["canonical_ast_hash"] for r in rows if r["settings"]["region"] == "TWN"}
    assert prior.isdisjoint(r["canonical_ast_hash"] for r in again["items"])


def test_catalog_validator_handles_raw_brain_operator_docstrings(lab):
    q, mr, _ = lab
    raw_docs = [
        ("add", "REGULAR", "add(x, y, filter = false), x + y"),
        ("max", "REGULAR", "max(x, y, ..)"),
        ("min", "REGULAR", "min(x, y ..)"),
        (
            "bucket",
            "REGULAR",
            (
                "bucket(rank(x), range=\u201c0, 1, 0.1\u201d)\r\nor\r\n"
                "bucket(rank(x), buckets=\u201c2,5\u201d)"
            ),
        ),
        ("ts_backfill", "REGULAR", "ts_backfill(x,d, k=1)"),
    ]
    with q.db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO operator_ref(name, scope, signature, updated_at)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(name) DO UPDATE SET scope=excluded.scope, signature=excluded.signature
            """,
            raw_docs,
        )
    exprs = [
        "add(x, y, z, filter=true)",
        "add(x, y, z, w, filter=true)",
        "max(x, y, z)",
        "bucket(rank(x), range='0,1,0.2')",
        "ts_backfill(x, 22, ignore=NAN)",
    ]
    verdicts = q.catalog.validate_expressions(exprs, fields=["x", "y", "z", "w"])["results"]
    assert all(v["ok"] for v in verdicts), verdicts
    rid = mr.create_run("raw_docs_composite", {})["id"]
    result = mr.feed(
        rid,
        {
            "preview": True,
            "spec": {
                "strategy": "composite",
                "min_fields": 2,
                "max_fields": 4,
                "max_ops": 24,
                "use_backfill": True,
                "count": 20,
                "seed": 11,
            },
        },
    )
    assert len(result["items"]) == 20
    assert {len(ast_from_dict(r["ast"]).args) for r in result["items"]} == {2, 3, 4}
