"""Immutable, unit-checked Regular expressions and syntax-based trial identities."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from . import fastexpr as fx

Unit = Literal["MATRIX", "VECTOR", "GROUP", "SCALAR"]
REDUCERS = ("vec_avg", "vec_sum", "vec_max", "vec_min", "vec_std_dev")
SIZE_MARKERS = ("mktcap", "market_value", "market_cap")
_COMMUTATIVE = {"add", "multiply", "max", "min", "+", "*"}


@dataclass(frozen=True)
class FieldNode:
    name: str
    unit: Unit = "MATRIX"
    dataset_id: str = ""

    def __post_init__(self):
        if not self.name.isidentifier() or self.unit not in ("MATRIX", "VECTOR", "GROUP"):
            raise ValueError("Invalid field")
        if self.unit == "GROUP" and is_size(self.name):
            raise ValueError("Numeric size requires a bucket")


def is_size(name):
    return any(marker in name.lower() for marker in SIZE_MARKERS)


@dataclass(frozen=True)
class ConstNode:
    value: int | float | str | bool
    unit: Unit = field(default="SCALAR", init=False)

    def __post_init__(self):
        token = str(self.value)
        if not isinstance(self.value, (int, float, str)) or (
            isinstance(self.value, str)
            and token.lower() not in fx._CONSTANTS
            and (fx.tokenize(token) != [token] or token[0] not in "0123456789.'\"")
        ):
            raise ValueError("Invalid constant")


@dataclass(frozen=True)
class UnaryNegNode:
    child: ASTNode

    def __post_init__(self):
        _numeric(self.child)

    @property
    def unit(self):
        return self.child.unit


@dataclass(frozen=True)
class BinaryNode:
    op: str
    left: ASTNode
    right: ASTNode

    def __post_init__(self):
        if self.op not in fx._PRECEDENCE:
            raise ValueError("Invalid binary operator")
        _numeric(self.left)
        _numeric(self.right)

    @property
    def unit(self):
        return "MATRIX" if "MATRIX" in (self.left.unit, self.right.unit) else "SCALAR"


def _numeric(node):
    if node.unit not in ("MATRIX", "SCALAR"):
        raise ValueError("Expected numeric input")


def _window(node):
    if not isinstance(node, ConstNode):
        return False
    try:
        value = Decimal(str(node.value))
        return value.is_finite() and value > 0 and value == value.to_integral_value()
    except InvalidOperation:
        return False


@dataclass(frozen=True)
class OpNode:
    op: str
    args: tuple[ASTNode, ...]
    kwargs: tuple[tuple[str, ASTNode], ...] = ()

    @property
    def unit(self):
        return "GROUP" if self.op in ("bucket", "densify", "group_cartesian_product") else "MATRIX"

    def __post_init__(self):
        object.__setattr__(self, "args", tuple(self.args))
        pairs = self.kwargs.items() if isinstance(self.kwargs, dict) else self.kwargs
        object.__setattr__(self, "kwargs", tuple((k, v) for k, v in pairs))
        sig = fx.SIGNATURES.get(self.op)
        if sig is None or self.op == "ts_ir" or len(dict(self.kwargs)) != len(self.kwargs):
            raise ValueError(f"Unsupported operator {self.op}")
        call = fx.Node(
            "call",
            self.op,
            tuple(fx.Node("arg", "") for _ in self.args)
            + tuple(fx.Node("keyword", k) for k, _ in self.kwargs),
        )
        if error := fx._check_call(call, sig):
            raise ValueError(error)
        names = [s.strip().split("=")[0] for s in sig.split(",")]
        if "..." in names:
            names = names[:2] + ["x"] * (len(self.args) - 2)
        for key, child in (*zip(names, self.args), *self.kwargs):
            if self.op.startswith("vec_"):
                if self.op not in REDUCERS or child.unit != "VECTOR":
                    raise ValueError("Expected a supported VECTOR reduction")
            elif self.op == "densify":
                if not isinstance(child, FieldNode) or child.unit != "GROUP":
                    raise ValueError("densify requires a GROUP field")
            elif key.startswith("group"):
                if child.unit != "GROUP":
                    raise ValueError("Expected GROUP")
            elif key in ("x", "y", "z", "weight", "condition"):
                _numeric(child)
                if self.op == "ts_backfill" and isinstance(child, OpNode) and child.op == self.op:
                    raise ValueError("Nested backfill")
            elif child.unit != "SCALAR":
                raise ValueError(f"Expected scalar {key}")
            elif key in ("d", "lookback") and not _window(child):
                raise ValueError("Expected positive integer window")


ASTNode = FieldNode | ConstNode | OpNode | UnaryNegNode | BinaryNode


def matrix(node: FieldNode, reducer="vec_avg"):
    if node.unit == "VECTOR":
        return OpNode(reducer, (node,))
    if node.unit != "MATRIX":
        raise ValueError("Expected MATRIX or VECTOR")
    return node


def group_key(node: FieldNode, window=66, reducer="vec_avg"):
    if node.unit == "GROUP":
        return OpNode("densify", (node,))
    if not is_size(node.name):
        raise ValueError("Expected group or numeric size")
    filled = OpNode("ts_backfill", (matrix(node, reducer), ConstNode(window)))
    return OpNode("bucket", (OpNode("rank", (filled,)),), (("range", ConstNode("'0,1,0.2'")),))


def children(node):
    if isinstance(node, BinaryNode):
        return (node.left, node.right)
    if isinstance(node, UnaryNegNode):
        return (node.child,)
    if isinstance(node, OpNode):
        return node.args + tuple(v for _, v in node.kwargs)
    return ()


def walk(node):
    yield node
    for child in children(node):
        yield from walk(child)


def ast_datasets(node) -> set[str]:
    return {n.dataset_id for n in walk(node) if isinstance(n, FieldNode) and n.dataset_id}


def ast_op_count(node) -> int:
    return sum(isinstance(n, (OpNode, BinaryNode, UnaryNegNode)) for n in walk(node))


def ast_to_fastexpr(node) -> str:
    if isinstance(node, FieldNode):
        return node.name
    if isinstance(node, ConstNode):
        return str(node.value).lower() if isinstance(node.value, bool) else str(node.value)
    if isinstance(node, UnaryNegNode):
        return f"(-{ast_to_fastexpr(node.child)})"
    if isinstance(node, BinaryNode):
        return f"({ast_to_fastexpr(node.left)} {node.op} {ast_to_fastexpr(node.right)})"
    parts = [ast_to_fastexpr(a) for a in node.args]
    parts.extend(f"{key}={ast_to_fastexpr(v)}" for key, v in node.kwargs)
    return f"{node.op}({', '.join(parts)})"


def ast_to_dict(node) -> dict:
    data = {"unit": node.unit}
    if isinstance(node, FieldNode):
        return dict(data, kind="field", name=node.name, dataset_id=node.dataset_id)
    if isinstance(node, ConstNode):
        return dict(data, kind="const", value=node.value)
    if isinstance(node, UnaryNegNode):
        return dict(data, kind="neg", child=ast_to_dict(node.child))
    if isinstance(node, BinaryNode):
        return dict(
            data,
            kind="binary",
            op=node.op,
            left=ast_to_dict(node.left),
            right=ast_to_dict(node.right),
        )
    return dict(
        data,
        kind="op",
        op=node.op,
        args=list(map(ast_to_dict, node.args)),
        kwargs={k: ast_to_dict(v) for k, v in node.kwargs},
    )


def ast_from_dict(d) -> ASTNode:
    match d["kind"]:
        case "field":
            return FieldNode(d["name"], d["unit"], d.get("dataset_id", ""))
        case "const":
            return ConstNode(d["value"])
        case "neg":
            return UnaryNegNode(ast_from_dict(d["child"]))
        case "binary":
            return BinaryNode(d["op"], ast_from_dict(d["left"]), ast_from_dict(d["right"]))
        case "op":
            return OpNode(
                d["op"],
                tuple(map(ast_from_dict, d["args"])),
                tuple((k, ast_from_dict(v)) for k, v in d.get("kwargs", {}).items()),
            )
        case _:
            raise ValueError("Unknown AST node")


def parse_fastexpr_to_ast(expr, field_meta=None) -> ASTNode | None:
    meta = field_meta or {}

    def bind(n):
        name = n.value
        if n.kind == "literal" or (n.kind == "name" and name.lower() in fx._CONSTANTS):
            return ConstNode(int(name) if name.isdigit() else name)
        if n.kind == "name":
            row = meta.get(name, {})
            if isinstance(row, FieldNode):
                return row
            if isinstance(row, str):
                row = {"type": row}
            unit = (
                row.get("type") or row.get("unit") or ("GROUP" if name in fx.GROUPS else "MATRIX")
            )
            return FieldNode(name, unit.upper(), row.get("dataset_id", ""))
        if n.kind == "op":
            if len(n.args) == 2:
                return BinaryNode(name, *map(bind, n.args))
            if name == "-":
                return UnaryNegNode(bind(n.args[0]))
        if n.kind == "call":
            return OpNode(
                name,
                tuple(bind(a) for a in n.args if a.kind != "keyword"),
                tuple((a.value, bind(a.args[0])) for a in n.args if a.kind == "keyword"),
            )
        raise ValueError("Unsupported expression")

    try:
        (root,) = fx.parse_expression(expr).args
        node = bind(root)
        return None if node.unit == "VECTOR" else node
    except (ValueError, TypeError, RecursionError):
        return None


def _syntax(n, mode):
    value = n.value
    if n.kind == "literal" and value[0] not in "'\"":
        if mode == "exact":
            number = Decimal(value)
            _, digits, exponent = number.as_tuple()
            raw = "".join(map(str, digits))
            significant = raw.rstrip("0")
            value = (significant, exponent + len(raw) - len(significant)) if number else ("0", 0)
        else:
            value = "#"
    if mode == "shape" and n.kind == "name" and value.lower() not in fx._CONSTANTS:
        value = "_"
    args = [_syntax(a, mode) for a in n.args if a.kind != "keyword"]
    kwargs = sorted(_syntax(a, mode) for a in n.args if a.kind == "keyword")
    if n.kind in ("call", "op") and value in _COMMUTATIVE and len(args) == 2:
        args.sort(key=repr)
    return n.kind, value, args, kwargs


def _hash(expr_or_ast, mode):
    # Trial identity must not change as catalog metadata becomes available.
    expr = expr_or_ast if isinstance(expr_or_ast, str) else ast_to_fastexpr(expr_or_ast)
    try:
        data = json.dumps(_syntax(fx.parse_expression(expr), mode), separators=(",", ":"))
    except (ValueError, InvalidOperation, RecursionError):
        data = re.sub(r"\s+", "", expr)
    return hashlib.sha256(data.encode()).hexdigest()


def canonical_ast_hash(expr_or_ast, field_meta=None) -> str:
    return _hash(expr_or_ast, "exact")


def core_hash(expr_or_ast, field_meta=None) -> str:
    return _hash(expr_or_ast, "core")


def family_signature(node) -> str:
    return _hash(node, "shape")
