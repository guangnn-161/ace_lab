"""Bounded, local, typed candidate streams for Master Regular."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import InitVar, dataclass, replace
from itertools import chain, islice, product

from . import fastexpr
from .evolution import MapElitesArchive, ThompsonBandit, TPEConfigurator, rescue_tuner
from .trial_ledger import canonical_settings_hash, scope_settings
from .typed_ast import (
    REDUCERS,
    BinaryNode,
    ConstNode,
    FieldNode,
    OpNode,
    UnaryNegNode,
    ast_datasets,
    ast_op_count,
    ast_to_dict,
    ast_to_fastexpr,
    canonical_ast_hash,
    children,
    core_hash,
    family_signature,
    group_key,
    is_size,
    matrix,
    parse_fastexpr_to_ast,
    walk,
)

WINDOWS = (5, 10, 22, 44, 66, 88, 126, 176)
TIME_OPS = (
    "ts_mean",
    "ts_av_diff",
    "ts_zscore",
    "ts_decay_linear",
    "ts_delta",
    "ts_scale",
    "ts_rank",
)
SEEDS = ("forge", "ortho_inner_rank", "composite", "group_neutral")
EVOLVE = ("path_relink", "vns", "tpe_tune", "rescue_tuner")


@dataclass(frozen=True)
class FormulaSpec:
    version: int = 1
    count: int = 60
    max_new_trials: InitVar[int | None] = None
    pack_multiple: int = 10
    strategy: str = "auto"
    single_dataset: bool = True
    underutilized_only: bool = True
    max_dataset_alpha_count: int = 600
    min_coverage: float = 0.6
    field_novelty: str = "any"
    dataset_ids: tuple[str, ...] = ()
    field_ids: tuple[str, ...] = ()
    exclude_field_ids: tuple[str, ...] = ()
    allowed_operators: tuple[str, ...] = ()
    excluded_operators: tuple[str, ...] = ()
    max_ops: int = 6
    min_fields: int = 1
    max_fields: int = 4
    windows: tuple[int, ...] = WINDOWS
    settings_space: dict | None = None
    evolve_from_run: bool = True
    seed: int | None = None

    def __post_init__(self, max_new_trials):
        count = max_new_trials if max_new_trials is not None else self.count
        if any(
            type(x) is not int
            for x in (
                count,
                self.pack_multiple,
                self.version,
                self.max_ops,
                self.min_fields,
                self.max_fields,
                self.max_dataset_alpha_count,
            )
        ):
            raise ValueError("Expected integer budgets")
        object.__setattr__(self, "count", max(1, min(200, count)))
        if self.version != 1 or self.strategy not in ("auto", "evolution", *SEEDS, *EVOLVE):
            raise ValueError("Unsupported formula version or strategy")
        if self.field_novelty not in ("any", "platform_virgin", "locally_untested"):
            raise ValueError("Invalid field novelty")
        if not (
            1 <= self.max_ops <= 32
            and 1 <= self.min_fields <= self.max_fields
            and 1 <= self.pack_multiple <= 10
            and self.max_dataset_alpha_count >= 0
            and isinstance(self.min_coverage, (int, float))
            and 0 <= self.min_coverage <= 1
        ):
            raise ValueError("Invalid formula constraints")
        if any(
            type(x) is not bool
            for x in (self.single_dataset, self.underutilized_only, self.evolve_from_run)
        ):
            raise ValueError("Expected boolean switches")
        if self.seed is not None and type(self.seed) is not int:
            raise ValueError("Invalid seed")
        for name in (
            "dataset_ids",
            "field_ids",
            "exclude_field_ids",
            "allowed_operators",
            "excluded_operators",
            "windows",
        ):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)):
                raise TypeError(f"Invalid {name}")
            if name == "windows":
                if not values or any(type(w) is not int or w < 1 for w in values):
                    raise ValueError("Expected positive integer windows")
            elif any(not isinstance(v, str) or not v for v in values):
                raise ValueError(f"Invalid {name}")
            object.__setattr__(self, name, tuple(dict.fromkeys(values)))
        if self.settings_space is not None:
            if not isinstance(self.settings_space, dict):
                raise ValueError("Invalid settings_space")
            TPEConfigurator(self.settings_space)

    @classmethod
    def from_dict(cls, data):
        try:
            if not isinstance(data, dict):
                raise TypeError("Expected formula spec object")
            args = dict(data)
            if "count" in args:
                args.pop("max_new_trials", None)
            return cls(**args)
        except TypeError as exc:
            raise ValueError(str(exc)) from exc

    def allows(self, op):
        return op not in self.excluded_operators and (
            not self.allowed_operators or op in self.allowed_operators
        )


def _time(op, x, window):
    return OpNode(op, (x, ConstNode(window)))


def _rank(x):
    return OpNode("rank", (x,))


def _edits(node, edit):
    """Change exactly one subtree and recheck its enclosing contracts."""
    yield from edit(node)
    for i, child in enumerate(children(node)):
        for replacement in _edits(child, edit):
            try:
                if isinstance(node, BinaryNode):
                    yield replace(node, **{("left", "right")[i]: replacement})
                elif isinstance(node, UnaryNegNode):
                    yield UnaryNegNode(replacement)
                elif i < len(node.args):
                    yield replace(node, args=node.args[:i] + (replacement,) + node.args[i + 1 :])
                else:
                    pairs = list(node.kwargs)
                    j = i - len(node.args)
                    pairs[j] = (pairs[j][0], replacement)
                    yield replace(node, kwargs=tuple(pairs))
            except ValueError:
                continue


class ASTPathRelinker:
    def relink(self, left, right=None):
        def bridge(node):
            if isinstance(node, OpNode) and node.op == "ts_backfill" and node.args:
                yield node.args[0]
                for op in ("ts_zscore", "ts_av_diff", "ts_scale", "ts_delta"):
                    yield _time(op, node.args[0], 66)

        for parent in (left, right):
            if parent is not None:
                yield from _edits(parent, bridge)
        if right is None:
            return
        for base, donor in ((left, right), (right, left)):

            def swap(node, base=base, donor=donor):
                if node is not base and node.unit != "SCALAR":
                    for term in walk(donor):
                        if term != node and type(term) is type(node) and term.unit == node.unit:
                            yield term

            for result in _edits(base, swap):
                if result != donor:
                    yield result


class VNS:
    def __init__(self, windows=WINDOWS):
        self.windows = windows

    def neighbors(self, node, fields=(), *, turnover=0, sharpe=0):
        def windows(n):
            if isinstance(n, OpNode) and n.op in (*TIME_OPS, "ts_backfill") and len(n.args) == 2:
                for w in self.windows:
                    if ConstNode(w) != n.args[1]:
                        yield replace(n, args=(n.args[0], ConstNode(w)))

        def operators(n):
            if isinstance(n, OpNode) and n.op in (*TIME_OPS, *REDUCERS) and not n.kwargs:
                for op in REDUCERS if n.op in REDUCERS else TIME_OPS:
                    if n.op != op:
                        yield replace(n, op=op)

        def terms(n):
            if isinstance(n, FieldNode):
                yield from (f for f in fields if f != n and f.unit == n.unit)

        for edit in (windows, operators, terms):
            yield from _edits(node, edit)
        if turnover > 0.20:
            yield _time("ts_decay_linear", node, self.windows[0])
            yield OpNode("hump", (node,))
        if sharpe <= -1.2:
            yield UnaryNegNode(node)


def _seeds(strategy, fields, spec, usage):
    ops = sorted(filter(spec.allows, TIME_OPS), key=lambda op: usage[op])
    reducers = sorted(filter(spec.allows, REDUCERS), key=lambda op: usage[op])
    signals = [f for f in fields if f.unit == "MATRIX" or (f.unit == "VECTOR" and reducers)]
    if not signals:
        return

    def signal(f, i):
        return matrix(f, reducers[i % len(reducers)] if reducers else "vec_avg")

    if strategy == "forge":
        if spec.min_fields > 1:
            return
        for offset in range(0, len(signals), spec.pack_multiple):
            for f in signals[offset : offset + spec.pack_multiple]:
                yield _rank(signal(f, 0))
            if ops:
                for j, f in enumerate(signals[offset : offset + spec.pack_multiple], offset):
                    yield _time(ops[j % len(ops)], signal(f, j), spec.windows[0])
        for i in range(1, len(reducers)):
            for f in signals:
                if f.unit == "VECTOR":
                    yield _rank(signal(f, i))
        for i, (w, op) in enumerate(product(spec.windows, ops)):
            for j, f in enumerate(signals):
                x = _time(op, signal(f, i + j), w)
                if w != spec.windows[0] or op != ops[j % len(ops)]:
                    yield x
                yield _rank(x)
    elif strategy == "group_neutral":
        keys = [f for f in fields if f.unit == "GROUP" or is_size(f.name)]
        keys += [
            FieldNode(g, "GROUP")
            for g in ("sector", "industry", "subindustry")
            if g not in spec.exclude_field_ids
        ]
        for i, w in enumerate(spec.windows):
            for key, op, f in product(keys, ("group_rank", "group_zscore"), signals):
                if f == key or (key.unit == "VECTOR" and not reducers):
                    continue
                group = (
                    group_key(key, w, reducers[0] if reducers else "vec_avg")
                    if key.dataset_id
                    else key
                )
                x = signal(f, i)
                if i == 0 or is_size(key.name):
                    yield OpNode(op, (x, group))
                if ops:
                    yield OpNode(op, (_time(ops[i % len(ops)], x, w), group))
    elif strategy == "ortho_inner_rank" and len(signals) >= 2 and spec.max_ops >= 5:
        pairs = [(66, 44), (176, 44), (10, 22), (88, 44), (66, 66), (44, 44)]
        pairs = [p for p in pairs if set(p) <= set(spec.windows)]
        if not ops or not spec.allows("rank") or not any(map(spec.allows, ("+", "-"))):
            return
        for k in range(len(ops) ** 2):
            rest = (p for p in product(spec.windows, repeat=2) if p not in pairs)
            for i, (w1, w2) in enumerate(chain(pairs, rest)):
                for j, f in enumerate(signals):
                    a = ops[(i + j + k // len(ops)) % len(ops)]
                    b = ops[(i + j + k + 1) % len(ops)]
                    g = signals[(j + 1 + k % (len(signals) - 1)) % len(signals)]
                    x, y = signal(f, i), signal(g, i + 1)
                    for sign in ("+", "-"):
                        yield BinaryNode(sign, _rank(_time(a, x, w1)), _rank(_time(b, y, w2)))
    elif strategy == "composite" and spec.max_ops >= 9 and ops:
        for i, w in enumerate(spec.windows):
            for n in range(max(2, spec.min_fields), min(4, spec.max_fields, len(signals)) + 1):
                for j in range(len(signals)):
                    for signs in product((1, -1), repeat=n):
                        terms = []
                        for k, sign in enumerate(signs):
                            x = signal(signals[(j + k) % len(signals)], i + k)
                            ranked = _rank(_time(ops[(i + k) % len(ops)], x, w))
                            centered = OpNode("subtract", (ranked, ConstNode(0.5)))
                            weight = ConstNode(1) if sign == 1 else UnaryNegNode(ConstNode(1))
                            terms.append(BinaryNode("*", weight, centered))
                        yield OpNode("add", tuple(terms), (("filter", ConstNode(True)),))


def _interleave(streams, pack=1):
    active = list(streams)
    while active:
        for stream in active.copy():
            batch = list(islice(stream, pack))
            yield from batch
            if len(batch) < pack:
                active.remove(stream)


class FormulaSearch:
    def __init__(self, catalog, ledger, run, spec, *, allow_duplicates=False):
        self.catalog, self.ledger, self.run, self.spec = catalog, ledger, run, spec
        self.rng = random.Random(spec.seed)
        owner = run["owner"]
        ledger.seed_from_history(owner)
        self.known = set() if allow_duplicates else ledger.known_trials(owner)
        self.skipped = set()
        self.usage = Counter()
        self.evidence = []
        with ledger.db.connect() as conn:
            for row in conn.execute(
                "SELECT expression FROM sim_trial_ledger WHERE owner=? AND status!='UNSENT'",
                (owner,),
            ):
                try:
                    self.usage.update(fastexpr.tokenize(row[0]))
                except ValueError:
                    continue
            if spec.evolve_from_run:
                for row in conn.execute(
                    """
                    SELECT s.*,c.expression, e.status,e.metrics_json,rc.reasons_json,r.prod_corr
                    FROM mr_evaluations e JOIN mr_run_scopes s ON s.owner=e.owner AND s.id=e.scope_id
                    JOIN mr_candidates c ON c.owner=e.owner AND c.id=e.candidate_id
                    LEFT JOIN mr_run_candidates rc ON rc.owner=e.owner AND rc.scope_id=s.id AND rc.candidate_id=c.id
                    LEFT JOIN sim_results r ON r.alpha_owner=e.owner AND r.alpha_id=e.alpha_id
                    WHERE s.run_id=? AND e.owner=? AND e.status IN ('PASS','FAIL')
                    ORDER BY e.observed_at DESC
                """,
                    (run["id"], owner),
                ):
                    metrics = json.loads(row["metrics_json"])
                    if metrics.get("sharpe") is None:
                        continue
                    tags = json.loads(row["reasons_json"] or "[]")
                    self.evidence.append(
                        {
                            **metrics,
                            "expression": row["expression"],
                            "region": row["region"],
                            "settings": scope_settings(row),
                            "success": row["status"] == "PASS",
                            "strategy": tags[0] if tags else "",
                            "prod_corr": row["prod_corr"]
                            if row["prod_corr"] is not None
                            else metrics.get("prod_corr"),
                        }
                    )

    def _fields(self, scope):
        spec = self.spec
        context = {k: scope[k] for k in ("instrument", "region", "delay", "universe")}
        with self.ledger.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT c.field_id AS id, c.dataset_id, c.type, a.is_virgin, a.alpha_count
                FROM catalog_field_availability a JOIN catalog_field_concepts c USING(field_id)
                LEFT JOIN catalog_dataset_availability d
                  ON d.dataset_id=c.dataset_id AND d.instrument=a.instrument AND d.region=a.region
                  AND d.delay=a.delay AND d.universe=a.universe
                WHERE a.instrument=:instrument AND a.region=:region AND a.delay=:delay
                  AND a.universe=:universe AND a.available=1 AND a.coverage>=:coverage
                  AND coalesce(d.available,1)=1 AND (:all_ds OR coalesce(d.alpha_count,0)<=:cap)
                  AND (:datasets='[]' OR c.dataset_id IN (SELECT value FROM json_each(:datasets)))
                  AND (:fields='[]' OR c.field_id IN (SELECT value FROM json_each(:fields)))
                ORDER BY c.field_id
            """,
                {
                    **context,
                    "coverage": spec.min_coverage,
                    "all_ds": not spec.underutilized_only,
                    "cap": spec.max_dataset_alpha_count,
                    "datasets": json.dumps(spec.dataset_ids),
                    "fields": json.dumps(spec.field_ids),
                },
            ).fetchall()
        self.rng.shuffle(rows)
        rows.sort(key=lambda r: (not r["is_virgin"], self.usage[r["id"]], r["alpha_count"]))
        groups = defaultdict(list)
        for r in rows:
            ds, name, unit = r["dataset_id"], r["id"], (r["type"] or "MATRIX").upper()
            if (
                not ds
                or name in spec.exclude_field_ids
                or spec.field_novelty == "platform_virgin"
                and not r["is_virgin"]
                or spec.field_novelty == "locally_untested"
                and self.usage[name]
            ):
                continue
            if name.isidentifier() and unit in ("GROUP", "MATRIX", "VECTOR"):
                groups[ds].append(
                    FieldNode(name, "MATRIX" if unit == "GROUP" and is_size(name) else unit, ds)
                )
        return groups

    def _parents(self, scope, groups):
        meta = {f.name: f for fields in groups.values() for f in fields}
        parents = []
        settings = scope_settings(scope)
        for row in self.evidence:
            if any(
                row["settings"][k] != settings[k]
                for k in ("instrumentType", "region", "delay", "universe")
            ):
                continue
            node = parse_fastexpr_to_ast(row["expression"], meta)
            if (
                not node
                or node.unit != "MATRIX"
                or any(
                    isinstance(n, FieldNode)
                    and n.name not in meta
                    and n.name not in fastexpr.GROUPS
                    for n in walk(node)
                )
            ):
                continue
            datasets = ast_datasets(node)
            if datasets and (not self.spec.single_dataset or len(datasets) == 1):
                parents.append(
                    dict(row, node=node, dataset_id=min(datasets), family=family_signature(node))
                )
        return parents

    def _evolve(self, strategy, parents, groups, settings):
        if strategy == "path_relink":
            archive = MapElitesArchive()
            relinker = ASTPathRelinker()
            for p in parents:
                archive.add(p)
            for region, ds in archive.grids:
                for a, b in archive.pole_pairs(region, ds):
                    for node in relinker.relink(a["node"], b["node"]):
                        yield node, settings
            for p in parents:
                for node in relinker.relink(p["node"]):
                    yield node, settings
        elif strategy == "vns":
            vns = VNS(self.spec.windows)
            for p in parents:
                for node in vns.neighbors(
                    p["node"],
                    groups[p["dataset_id"]],
                    turnover=p.get("turnover") or 0,
                    sharpe=p["sharpe"],
                ):
                    yield node, settings
        else:
            tuner = TPEConfigurator(self.spec.settings_space)
            targets = rescue_tuner(parents) if strategy == "rescue_tuner" else parents
            for option in tuner.rank(parents):
                for p in targets:
                    node = p["node"]
                    if strategy == "rescue_tuner" and p["sharpe"] <= -1.2:
                        node = UnaryNegNode(node)
                    yield node, {**settings, **dict(zip(tuner.keys, option))}

    def _stream(self, strategy, scope, groups, parents):
        settings = scope_settings(scope)
        spec = self.spec
        if strategy in SEEDS:
            nodes = _interleave(
                _seeds(strategy, fields, spec, self.usage) for fields in groups.values()
            )
            stream = ((n, settings) for n in nodes)
        else:
            stream = self._evolve(strategy, parents, groups, settings)
        if spec.settings_space and strategy not in ("tpe_tune", "rescue_tuner"):
            tuner = TPEConfigurator(spec.settings_space)
            options = [{**settings, **dict(zip(tuner.keys, opt))} for opt in tuner.rank(parents)]
            stream = (
                (n, options[(i // spec.pack_multiple) % len(options)])
                for i, (n, _) in enumerate(stream)
            )
        for node, effective in islice(stream, max(5000, spec.count * 100)):
            ops = ast_op_count(node)
            if ops > spec.max_ops or node.unit != "MATRIX":
                continue
            datasets = ast_datasets(node)
            if not datasets or (spec.single_dataset and len(datasets) != 1):
                continue
            fields = {n.name for n in walk(node) if isinstance(n, FieldNode) and n.dataset_id}
            if not spec.min_fields <= len(fields) <= spec.max_fields:
                continue
            if any(
                not spec.allows("-" if isinstance(n, UnaryNegNode) else n.op)
                for n in walk(node)
                if isinstance(n, (OpNode, UnaryNegNode, BinaryNode))
            ):
                continue
            expr = ast_to_fastexpr(node)
            key = canonical_ast_hash(expr), canonical_settings_hash(effective)
            if key in self.known:
                self.skipped.add(key)
                continue
            self.known.add(key)
            yield {
                "expression": expr,
                "ast": ast_to_dict(node),
                "canonical_ast_hash": key[0],
                "core_hash": core_hash(expr),
                "family": family_signature(node),
                "strategy": strategy,
                "dataset_id": min(datasets),
                "scope_id": scope["id"],
                "op_count": ops,
                "settings": effective,
            }

    def _scope(self, scope):
        groups = self._fields(scope)
        if not groups:
            return
        parents = self._parents(scope, groups)
        strategy = self.spec.strategy
        if strategy in ("auto", "evolution"):
            arms = list(SEEDS if not parents or strategy == "auto" else ())
            if parents:
                arms.extend(EVOLVE)
            if self.spec.max_ops < 9 and "composite" in arms:
                arms.remove("composite")
        else:
            arms = [strategy]
        bandit = ThompsonBandit(arms, seed=self.spec.seed)
        for p in parents:
            bandit.update(p["strategy"], p["success"])
        streams = {a: self._stream(a, scope, groups, parents) for a in arms}
        shares = bandit.allocate(self.spec.count)
        yield from _interleave(islice(streams[a], n) for a, n in shares.items())
        yield from _interleave(streams.values())

    def generate(self, scopes):
        count = self.spec.count
        streams = _interleave((self._scope(s) for s in scopes), self.spec.pack_multiple)
        items = []
        while len(items) < count:
            batch = list(islice(streams, count - len(items)))
            if not batch:
                break
            verdicts = self.catalog.validate_expressions([r["expression"] for r in batch])[
                "results"
            ]
            items.extend(row for row, v in zip(batch, verdicts, strict=True) if v["ok"])
        return items
