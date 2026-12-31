"""Bounded, local, typed candidate streams for Master Regular."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import InitVar, dataclass, replace
from decimal import Decimal
from itertools import combinations, islice, product

from . import fastexpr
from .evolution import (
    TURNOVER_THRESHOLD,
    MapElitesArchive,
    ThompsonBandit,
    TPEConfigurator,
    rescue_tuner,
)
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

WINDOWS = (22, 44, 66, 88, 126, 176)
BACKFILL_WINDOWS = (22, 44, 63)
TIME_OPS = (
    "ts_arg_min",
    "ts_arg_max",
    "ts_mean",
    "ts_decay_linear",
    "ts_zscore",
    "ts_delta",
    "ts_median",
    "ts_scale",
    "ts_av_diff",
    "ts_rank",
)
WINDOW_ARGS = {
    op: (i, name)
    for op, signature in fastexpr.SIGNATURES.items()
    for i, param in enumerate(signature.split(","))
    if (name := param.split("=")[0].strip()) in ("d", "lookback")
}
SEEDS = ("forge", "ortho_inner_rank", "composite", "group_neutral")
EVOLVE = ("path_relink", "vns", "tpe_tune", "rescue_tuner")


@dataclass(frozen=True)
class FormulaSpec:
    version: int = 1
    count: int = 100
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
    use_backfill: bool = False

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
        object.__setattr__(self, "count", max(1, min(500, count)))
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
            for x in (
                self.single_dataset,
                self.underutilized_only,
                self.evolve_from_run,
                self.use_backfill,
            )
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


def _change_window(node, choose):
    if not isinstance(node, OpNode) or node.op not in WINDOW_ARGS:
        return node
    index, name = WINDOW_ARGS[node.op]
    positional = index < len(node.args)
    value = node.args[index] if positional else dict(node.kwargs).get(name)
    if value is None:
        return node
    current = Decimal(str(value.value))
    window = choose(current)
    if window == current:
        return node
    if positional:
        return replace(node, args=node.args[:index] + (ConstNode(window),) + node.args[index + 1 :])
    return replace(
        node, kwargs=tuple((k, ConstNode(window) if k == name else v) for k, v in node.kwargs)
    )


def _fit_windows(node, windows):
    def closest(current):
        return current if current in windows else min(windows, key=lambda w: abs(w - current))

    def fit(n):
        if isinstance(n, BinaryNode):
            return replace(n, left=fit(n.left), right=fit(n.right))
        if isinstance(n, UnaryNegNode):
            return replace(n, child=fit(n.child))
        if isinstance(n, OpNode):
            return _change_window(
                replace(
                    n, args=tuple(map(fit, n.args)), kwargs=tuple((k, fit(v)) for k, v in n.kwargs)
                ),
                closest,
            )
        return n

    return fit(node)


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


def _window_moves(node, windows, *, longer_only=False):
    def edit(n):
        for w in windows:
            candidate = _change_window(
                n, lambda current, w=w: current if longer_only and w <= current else w
            )
            if candidate is not n:
                yield candidate

    yield from _edits(node, edit)


def _smooth(node, windows):
    longest_first = sorted(windows, reverse=True)
    for op in ("ts_decay_linear", "ts_mean"):
        yield _time(op, node, longest_first[0])
    yield from _window_moves(node, longest_first, longer_only=True)


class ASTPathRelinker:
    def __init__(self, windows=WINDOWS):
        self.windows = windows

    def relink(self, left, right=None):
        left = _fit_windows(left, self.windows)
        right = _fit_windows(right, self.windows) if right is not None else None

        def bridge(node):
            if isinstance(node, OpNode) and node.op == "ts_backfill" and node.args:
                yield node.args[0]
                for w, op in product(
                    self.windows, ("ts_zscore", "ts_av_diff", "ts_scale", "ts_delta")
                ):
                    yield _time(op, node.args[0], w)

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
        node = _fit_windows(node, self.windows)

        def operators(n):
            if isinstance(n, OpNode) and not n.kwargs:
                if n.op in REDUCERS:
                    pool = REDUCERS
                elif n.op in TIME_OPS and len(n.args) == 2:
                    pool = TIME_OPS
                else:
                    return
                for op in pool:
                    if n.op != op:
                        yield replace(n, op=op)

        def terms(n):
            if isinstance(n, FieldNode):
                yield from (f for f in fields if f != n and f.unit == n.unit)

        if turnover > TURNOVER_THRESHOLD:
            yield from _smooth(node, self.windows)
        if turnover > 0.20:
            yield OpNode("hump", (node,))
        if sharpe <= -1.2:
            yield UnaryNegNode(node)
        yield from _window_moves(node, self.windows)
        for edit in (operators, terms):
            yield from _edits(node, edit)


def _field_subsets(signals, size, *, start_offset=0):
    # Rotate each set of offsets around the dataset before changing the spacing.
    for offsets in combinations(range(1, len(signals)), size - 1):
        for step in range(len(signals)):
            start = (start_offset + step) % len(signals)
            yield tuple(signals[(start + k) % len(signals)] for k in (0, *offsets))


def _seeds(strategy, fields, spec, usage, rng):
    ops = sorted(filter(spec.allows, TIME_OPS), key=lambda op: usage[op])
    reducers = tuple(filter(spec.allows, REDUCERS))
    signals = [f for f in fields if f.unit == "MATRIX" or (f.unit == "VECTOR" and reducers)]
    if not signals:
        return
    backfill = spec.use_backfill and strategy != "ortho_inner_rank" and spec.allows("ts_backfill")
    reductions = Counter()
    op_start = rng.randrange(len(ops)) if ops else 0
    window_start = rng.randrange(len(spec.windows))
    backfill_start = rng.randrange(len(BACKFILL_WINDOWS))
    sign_start = rng.randrange(16)
    field_start = rng.randrange(len(signals))

    def signal(f, i):
        if f.unit == "VECTOR":
            x = matrix(f, reducers[reductions[f] % len(reducers)])
            reductions[f] += 1
        else:
            x = f
        return (
            _time("ts_backfill", x, BACKFILL_WINDOWS[(backfill_start + i) % len(BACKFILL_WINDOWS)])
            if backfill
            else x
        )

    def timed(f, i, op_index, window_index):
        op = ops[(op_start + op_index) % len(ops)]
        w = spec.windows[(window_start + window_index) % len(spec.windows)]
        return _time(op, signal(f, i), w)

    if strategy == "forge":
        if spec.min_fields > 1:
            return
        signs = (1, -1) if spec.allows("-") else (1,)
        for j, f in enumerate(signals):
            yield _rank(signal(f, j))
            if ops:
                x = timed(f, j, j, j)
                yield UnaryNegNode(x) if signs[(sign_start + j) % len(signs)] < 0 else x
        for i in range(1, len(reducers)):
            for f in signals:
                if f.unit == "VECTOR":
                    yield _rank(signal(f, i))
        for i, (w, op) in enumerate(product(range(len(spec.windows)), range(len(ops)))):
            for j, f in enumerate(signals):
                x = timed(f, i + j, op + j, w + op + j)
                for k, sign in enumerate(signs):
                    if i or k != (sign_start + j) % len(signs):
                        yield UnaryNegNode(x) if sign < 0 else x
                yield _rank(x)
    elif strategy == "group_neutral":
        keys = [f for f in fields if f.unit == "GROUP" or is_size(f.name)]
        keys += [
            FieldNode(g, "GROUP")
            for g in ("sector", "industry", "subindustry")
            if g not in spec.exclude_field_ids
        ]
        for i, w in enumerate(spec.windows):
            for j, (key, op, f) in enumerate(
                product(keys, ("group_rank", "group_zscore"), signals)
            ):
                if f == key or (key.unit == "VECTOR" and not reducers):
                    continue
                group_window = BACKFILL_WINDOWS[(i + j) % len(BACKFILL_WINDOWS)] if backfill else w
                group = (
                    group_key(key, group_window, reducers[0] if reducers else "vec_avg")
                    if key.dataset_id
                    else key
                )
                x = signal(f, i + j)
                if i == 0 or is_size(key.name):
                    yield OpNode(op, (x, group))
                if ops:
                    yield OpNode(op, (_time(ops[i % len(ops)], x, w), group))
    elif ops and spec.allows("rank"):
        if strategy == "ortho_inner_rank":
            sizes = (2,) if spec.min_fields <= 2 <= spec.max_fields and spec.max_ops >= 5 else ()
            signs = tuple(filter(spec.allows, ("+", "-")))
            if not signs:
                return
        else:
            sizes = range(
                max(2, spec.min_fields), min(4, spec.max_fields, (spec.max_ops - 1) // 3) + 1
            )
        sizes = tuple(n for n in sizes if n <= len(signals))
        if not sizes:
            return
        if strategy == "composite" and len(sizes) > 1:
            size_start = rng.randrange(len(sizes))
            sizes = sizes[size_start:] + sizes[:size_start]
        for i, (w, op) in enumerate(product(range(len(spec.windows)), range(len(ops)))):
            subsets = _interleave(
                _field_subsets(signals, n, start_offset=field_start) for n in sizes
            )
            for j, subset in enumerate(subsets):
                legs = [
                    _rank(timed(f, i + j + k, op + j + k, w + op + j + k))
                    for k, f in enumerate(subset)
                ]
                mask = sign_start + i + j
                if strategy == "ortho_inner_rank":
                    sign = signs[mask % len(signs)]
                    if sign == "-" and (mask // len(signs)) % 2:
                        legs.reverse()
                    yield BinaryNode(sign, *legs)
                else:
                    terms = []
                    for k, leg in enumerate(legs):
                        centered = OpNode("subtract", (leg, ConstNode(0.5)))
                        if spec.allows("-") and mask & (1 << k):
                            centered = UnaryNegNode(centered)
                        terms.append(centered)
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

    def _evolve(self, strategy, parents, groups, settings, evidence):
        if strategy == "path_relink":
            archive = MapElitesArchive()
            relinker = ASTPathRelinker(self.spec.windows)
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
            targets = [(p, _fit_windows(p["node"], self.spec.windows)) for p in targets]
            for option in tuner.rank(evidence):
                effective = {**settings, **dict(zip(tuner.keys, option))}
                for p, node in targets:
                    if strategy == "rescue_tuner" and p["sharpe"] <= -1.2:
                        node = UnaryNegNode(node)
                    if strategy == "rescue_tuner" and (p.get("turnover") or 0) > TURNOVER_THRESHOLD:
                        for smoothed in _smooth(node, self.spec.windows):
                            yield smoothed, effective
                    yield node, effective

    def _stream(self, strategy, scope, groups, parents):
        settings = scope_settings(scope)
        spec = self.spec
        if strategy in SEEDS:
            nodes = _interleave(
                _seeds(strategy, fields, spec, self.usage, self.rng) for fields in groups.values()
            )
            stream = ((n, settings) for n in nodes)
        else:
            by_dataset = defaultdict(list)
            for parent in parents:
                by_dataset[parent["dataset_id"]].append(parent)
            stream = _interleave(
                self._evolve(strategy, rows, groups, settings, parents)
                for rows in by_dataset.values()
            )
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

    def _scope(self, scope, groups, parents):
        strategy = self.spec.strategy
        if strategy in ("auto", "evolution"):
            arms = list(SEEDS if not parents or strategy == "auto" else ())
            if parents:
                arms.extend(EVOLVE)
            if self.spec.max_ops < 7 and "composite" in arms:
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
        contexts = []
        datasets = set()
        for scope in scopes:
            groups = self._fields(scope)
            if not groups:
                continue
            parents = self._parents(scope, groups)
            contexts.append((scope, groups, parents))
            if self.spec.strategy in EVOLVE or (self.spec.strategy == "evolution" and parents):
                datasets.update(p["dataset_id"] for p in parents)
            else:
                datasets.update(groups)
        cap = max(6, count // max(2, len(datasets) // 2)) if len(datasets) >= 10 else count
        streams = _interleave(
            (self._scope(*context) for context in contexts), self.spec.pack_multiple
        )
        items = []
        by_dataset = Counter()
        overflow = []
        while len(items) < count:
            batch = list(islice(streams, count - len(items)))
            if not batch:
                break
            verdicts = self.catalog.validate_expressions([r["expression"] for r in batch])[
                "results"
            ]
            for row, verdict in zip(batch, verdicts, strict=True):
                if not verdict["ok"]:
                    continue
                dataset = row["dataset_id"]
                if by_dataset[dataset] < cap:
                    items.append(row)
                    by_dataset[dataset] += 1
                elif len(overflow) < count:
                    overflow.append(row)
        if len(by_dataset) < 10:
            items.extend(overflow[: count - len(items)])
        return items
