"""Offline FastExpr parsing, validation and expression accounting."""

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

SIGNATURES = {
    name: params
    for params, names in {
        "x": "abs sign log sqrt inverse reverse is_nan not densify zscore "
        "vec_avg vec_sum vec_count vec_max vec_min vec_stddev "
        "vec_norm vec_range sigmoid tanh arc_cos arc_sin arc_tan exp log_diff s_log_1p days_from_last_change purify",
        "x, y": "divide power signed_power and or greater less equal not_equal greater_equal "
        "less_equal vector_neut vector_proj",
        "x, y, ...": "max min",
        "x, y, ..., filter=false": "add multiply",
        "x, y, filter=false": "subtract",
        "condition, x, y": "if_else",
        "x, y, z": "trade_when",
        "x, d": "ts_sum ts_mean ts_std_dev ts_product ts_delay ts_delta ts_arg_max ts_arg_min "
        "ts_max ts_min ts_zscore ts_av_diff ts_count_nans ts_median ts_skewness "
        "ts_kurtosis last_diff_value",
        "x, k=0.5": "ts_weighted_delay",
        "x, d, mode=1": "ts_returns",
        "x, d, buckets=10": "ts_entropy",
        "x, y, d": "ts_corr ts_covariance ts_co_skewness ts_co_kurtosis",
        "x, d, constant=0": "ts_rank ts_scale",
        "x, d, dense=false": "ts_decay_linear",
        "x, d, driver=gaussian": "ts_quantile",
        "x, lookback, k=1, ignore=NAN": "ts_backfill",
        "x, d, k, ignore=NAN": "kth_element",
        "x, d, factor=0.5": "ts_decay_exp_window",
        "y, x, d, lag=0, rettype=0": "ts_regression",
        "x, d, percentage=0.5": "ts_percentage",
        "": "ts_step",
        "x, hump=0.01": "hump",
        "x, rate=2": "rank",
        "x, std=4": "winsorize",
        "x, useStd=false, limit=0.0": "normalize",
        "x, scale=1, longscale=1, shortscale=1": "scale",
        "x, constant=0": "scale_down",
        "x, driver=gaussian, sigma=1.0": "quantile",
        "x, range='', buckets='', skipBoth=false, NaNGroup=false": "bucket",
        "x, group": "group_rank group_zscore group_scale group_neutralize group_sum "
        "group_count group_std_dev group_max group_min group_median",
        "x, group, constantCheck=false, tolerance=0.01, scale=1": "group_normalize",
        "x, weight, group": "group_mean",
        "x, group, d, std=4.0": "group_backfill",
        "group1, group2": "group_cartesian_product",
        "x, nth=0": "vec_choose",
        "x, d, k=2": "ts_moment",
    }.items()
    for name in names.split()
}
GROUPS = {"country", "industry", "subindustry", "currency", "market", "sector", "exchange"}
_CONSTANTS = {"true", "false", "nan", "inf", "pi", "gaussian", "uniform", "cauchy"}
_FREE = {"ts_backfill", "group_backfill"}
_TOKEN = re.compile(
    r"""\s+|//[^\n]*|/\*.*?\*/|[A-Za-z_]\w*|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"""
    r"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|==|!=|<=|>=|&&|\|\||\*\*|[-+*/^%<>=!?:(),;]""",
    re.DOTALL,
)
_PRECEDENCE = {
    "||": 1,
    "&&": 2,
    "==": 3,
    "!=": 3,
    ">": 4,
    "<": 4,
    ">=": 4,
    "<=": 4,
    "+": 5,
    "-": 5,
    "*": 6,
    "/": 6,
    "%": 6,
    "^": 7,
    "**": 7,
}


def tokenize(expr: str) -> list[str]:
    tokens = []
    pos = 0
    while pos < len(expr):
        match = _TOKEN.match(expr, pos)
        if not match:
            raise ValueError(f"Invalid character at position {pos}")
        token = match[0]
        if not token.isspace() and not token.startswith(("//", "/*")):
            tokens.append(token)
        pos = match.end()
    return tokens


@dataclass(frozen=True)
class Node:
    kind: str
    value: str
    args: tuple["Node", ...] = ()


class _Parser:
    def __init__(self, expr: str):
        self.tokens = tokenize(expr) + ["", ""]
        self.i = 0

    @property
    def current(self) -> str:
        return self.tokens[self.i]

    def take(self, expected: str | None = None) -> str:
        token = self.current
        if not token or (expected and expected != token):
            raise ValueError(f"Expected {expected or 'expression'} at token {self.i + 1}")
        self.i += 1
        return token

    def program(self) -> Node:
        nodes = []
        while self.current.isidentifier() and self.tokens[self.i + 1] == "=":
            name = self.take()
            self.take("=")
            nodes.append(Node("assign", name, (self.expression(),)))
            self.take(";")
        nodes.append(self.expression())
        if self.current == ";":
            self.take()
        if self.current:
            raise ValueError(f"Unexpected token {self.current}")
        return Node("program", "", tuple(nodes))

    def expression(self, minimum: int = 0) -> Node:
        token = self.take()
        if token in ("+", "-", "!"):
            left = Node("op", token, (self.expression(7),))
        elif token == "(":
            left = self.expression()
            self.take(")")
        elif token.isidentifier():
            left = self.call(token) if self.current == "(" else Node("name", token)
        elif token[0] in "\"'." or token[0].isdigit():
            left = Node("literal", token)
        else:
            raise ValueError(f"Unexpected token {token}")
        while (prec := _PRECEDENCE.get(self.current, -1)) >= minimum:
            op = self.take()
            right = self.expression(prec if op in ("^", "**") else prec + 1)
            left = Node("op", op, (left, right))
        if minimum == 0 and self.current == "?":
            self.take()
            yes = self.expression()
            self.take(":")
            left = Node("op", "?:", (left, yes, self.expression()))
        return left

    def call(self, name: str) -> Node:
        self.take("(")
        args = []
        keywords: set[str] = set()
        if self.current != ")":
            while True:
                if self.current.isidentifier() and self.tokens[self.i + 1] == "=":
                    key = self.take()
                    self.take("=")
                    if key in keywords:
                        raise ValueError(f"Duplicate argument {key}")
                    keywords.add(key)
                    args.append(Node("keyword", key, (self.expression(),)))
                elif keywords:
                    raise ValueError("Positional argument after keyword")
                else:
                    args.append(self.expression())
                if self.current != ",":
                    break
                self.take()
        self.take(")")
        return Node("call", name, tuple(args))


def parse_expression(expr: str) -> Node:
    return _Parser(expr).program()


def _inspect(expr: str) -> tuple[set[str], list[Node]]:
    fields: set[str] = set()
    locals_: set[str] = set()
    ops = []
    for statement in parse_expression(expr).args:
        stack = [statement]
        while stack:
            node = stack.pop()
            if (
                node.kind == "name"
                and node.value not in locals_
                and node.value.lower() not in _CONSTANTS
            ):
                fields.add(node.value)
            if node.kind in ("op", "call"):
                ops.append(node)
            stack.extend(reversed(node.args))
        if statement.kind == "assign":
            locals_.add(statement.value)
    return fields, ops


def _check_call(node: Node, params: str) -> str | None:
    parts = [p.strip() for p in params.split(",") if p.strip()]
    names = [p.split("=")[0].strip() for p in parts]
    required = {p for p in parts if "=" not in p and p != "..."}
    positional = sum(arg.kind != "keyword" for arg in node.args)
    keywords = {arg.value for arg in node.args if arg.kind == "keyword"}
    fixed = names[: names.index("...")] if "..." in names else names
    bound = set(fixed[:positional])
    if (
        ("..." not in names and positional > len(names))
        or keywords - set(names)
        or keywords & bound
        or required - (bound | keywords)
    ):
        return f"Expected {node.value}({params})"
    return None


def validate_expression(
    expr: str,
    fields: Iterable[str] | None = None,
    operators: Mapping[str, str] | None = None,
    multi_field: bool = True,
) -> dict[str, Any]:
    registry = SIGNATURES if operators is None else operators
    issues: list[str] = []
    try:
        names, ops = _inspect(expr)
    except (ValueError, RecursionError) as exc:
        names, ops = set(), []
        issues.append(str(exc))
    for op in ops:
        if op.kind != "call":
            continue
        if op.value not in registry:
            issues.append(f"Unknown operator {op.value}")
        elif error := _check_call(op, registry[op.value]):
            issues.append(error)
    if fields is not None:
        issues.extend(f"Unknown field {n}" for n in sorted(names - GROUPS - set(fields)))
    if not multi_field and len(names - GROUPS) > 1:
        issues.append("Multiple fields are disabled")
    return {
        "expr": expr,
        "ok": not issues,
        "issues": issues,
        "fields": sorted(names),
        "operators": [op.value for op in ops],
    }


def validate_batch(
    expressions: Iterable[str],
    fields: Iterable[str] | None = None,
    operators: Mapping[str, str] | None = None,
    multi_field: bool = True,
) -> list[dict[str, Any]]:
    allowed = None if fields is None else set(fields)
    return [validate_expression(expr, allowed, operators, multi_field) for expr in expressions]


def expand_templates(
    templates: Iterable[str],
    field_ids: Sequence[str],
    field2_ids: Sequence[str] | None = None,
    max_combos: int = 100,
) -> list[str]:
    result: dict[str, None] = {}
    if max_combos <= 0:
        return []
    for template in templates:
        second = field_ids if field2_ids is None else field2_ids
        for a in dict.fromkeys(field_ids) if "{field}" in template else [""]:
            for b in dict.fromkeys(second) if "{field2}" in template else [""]:
                if a and a == b:
                    continue
                result[template.replace("{field}", a).replace("{field2}", b)] = None
                if len(result) >= max_combos:
                    return list(result)
    return list(result)


def cluster_signature(expr: str, region: str, delay: int, track: str) -> str:
    try:
        shape = " ".join("#" if t[0].isdigit() or t.startswith(".") else t for t in tokenize(expr))
    except ValueError:
        # SuperAlpha selection/combo DSL or legacy text may include tokens outside core FastExpr.
        shape = re.sub(r"\d+(?:\.\d+)?", "#", re.sub(r"\s+", " ", (expr or "").strip()))
    return hashlib.sha256(f"{region.upper()}|{delay}|{track.upper()}|{shape}".encode()).hexdigest()


def is_super_expression(expr: str, alpha_source: str = "") -> bool:
    low = (expr or "").lower()
    if str(alpha_source or "").strip().upper() == "SUPER":
        return True
    if any(
        marker in low
        for marker in ("generate_stats(", "in(datacategories,", "in(datasets,", "in(datafields,", " -> ")
    ):
        return True
    return bool(re.search(r"\b(?:self_corr|combo_a|reduce_[a-z_]+)\s*\(", expr or "", re.IGNORECASE))


def compute_expression_budget(
    expr: str, *, field_datasets: Mapping[str, str] | None = None, operator_count: int | None = None
) -> dict[str, Any]:
    issues = []
    try:
        names, ops = _inspect(expr)
    except (ValueError, RecursionError) as exc:
        names, ops = set(), []
        issues.append(str(exc))
    fields = sorted(names - GROUPS)
    free = [op.value for op in ops if op.value in _FREE]
    count = len(ops) if operator_count is None else operator_count
    paid = max(0, count - len(free))
    if count < len(free):
        issues.append("Operator count is smaller than free operator count")
    if paid > 8:
        issues.append("More than 8 counted operators")
    if len(fields) > 3:
        issues.append("More than 3 non-grouping fields")
    ok = not issues
    mapping = field_datasets or {}
    datasets = sorted({mapping[f] for f in fields if mapping.get(f)})
    unknown = [f for f in fields if not mapping.get(f)]
    if unknown:
        issues.append("Unknown dataset for " + ", ".join(unknown))
    single = len(datasets) == 1 and not unknown
    return {
        "pp_budget_ok": ok,
        "operators_pp": paid,
        "n_ops": count,
        "free_operators": free,
        "fields": fields,
        "n_fields": len(fields),
        "datasets": datasets,
        "excluded_grouping_fields": sorted(names & GROUPS),
        "single_dataset": single,
        "issues": issues,
        "atom_estimated": single,
    }
