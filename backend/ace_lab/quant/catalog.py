"""Offline catalog queries and FastExpr tools."""

import time
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from . import fastexpr
from .db import QuantDB

if TYPE_CHECKING:
    from .brain import BrainClient

Row = dict[str, Any]


class CatalogService:
    def __init__(self, db: QuantDB, brain: "BrainClient | None"):
        self.db = db
        self.brain = brain

    def health(self) -> Row:
        with self.db.connect() as conn:
            totals = dict(
                conn.execute("""
                SELECT (SELECT count(*) FROM catalog_dataset_concepts) datasets,
                       (SELECT count(*) FROM catalog_field_concepts) fields,
                       (SELECT count(*) FROM (
                           SELECT instrument,region,delay,universe FROM catalog_dataset_availability
                           UNION SELECT instrument,region,delay,universe FROM catalog_field_availability
                       )) contexts
            """).fetchone()
            )
            totals["categories"] = [
                dict(row)
                for row in conn.execute(
                    "SELECT category,count(*) AS count FROM catalog_dataset_concepts "
                    "GROUP BY category ORDER BY category"
                )
            ]
            return totals

    def _list(
        self,
        kind: str,
        region: str | None,
        delay: int | None,
        universe: str | None,
        instrument: str,
        search: str | None,
        limit: int,
        offset: int,
        category: str | None = None,
        data_type: str | None = None,
        dataset_ids: Sequence[str] | None = None,
        field_ids: Sequence[str] | None = None,
    ) -> Row:
        key = f"{kind}_id"
        params: list[Any] = [instrument]
        join = [f"c.{key}=a.{key}", "a.instrument=?", "a.available=1"]
        where = []
        for column, value in (("region", region), ("delay", delay), ("universe", universe)):
            if value is not None:
                join.append(f"a.{column}=?")
                params.append(value)
        if len(join) == 3:
            where.append(
                f"(a.id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM catalog_{kind}_availability "
                f"other WHERE other.{key}=c.{key}))"
            )
        else:
            where.append("a.id IS NOT NULL")
        for column, value in (("category", category), ("type", data_type)):
            if value:
                where.append(f"c.{column}=?")
                params.append(value)
        for column, ids in (("dataset_id", dataset_ids), ("field_id", field_ids)):
            if ids is not None:
                if isinstance(ids, str):
                    ids = ids.split(",")
                where.append(f"c.{column} IN ({','.join('?' for _ in ids)})")
                params.extend(ids)
        if search:
            columns = [key, "description", "name" if kind == "dataset" else "dataset_id"]
            where.append("(" + " OR ".join(f"c.{col} LIKE ?" for col in columns) + ")")
            params.extend([f"%{search}%"] * len(columns))
        query = (
            f"FROM catalog_{kind}_concepts c LEFT JOIN catalog_{kind}_availability a "
            f"ON {' AND '.join(join)} WHERE {' AND '.join(where)} GROUP BY c.{key}"
        )
        limit = max(1, limit)
        with self.db.connect() as conn:
            total = conn.execute(f"SELECT count(*) FROM (SELECT 1 {query})", params).fetchone()[0]
            # SQLite selects the availability row with the largest coverage per concept.
            rows = conn.execute(
                f"SELECT c.{key} AS id,c.*,a.*,max(a.coverage) AS best_coverage "
                f"{query} ORDER BY c.{key} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            )
            items = [dict(row) for row in rows]
        return {kind + "s": items, "total": total, "page_full": len(items) == limit}

    def list_datasets(
        self,
        region: str | None = None,
        delay: int | None = None,
        universe: str | None = None,
        instrument: str = "EQUITY",
        category: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Row:
        return self._list(
            "dataset", region, delay, universe, instrument, search, limit, offset, category=category
        )

    def list_fields(
        self,
        dataset_ids: Sequence[str] | None = None,
        field_ids: Sequence[str] | None = None,
        region: str | None = None,
        delay: int | None = None,
        universe: str | None = None,
        instrument: str = "EQUITY",
        data_type: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Row:
        return self._list(
            "field",
            region,
            delay,
            universe,
            instrument,
            search,
            limit,
            offset,
            data_type=data_type,
            dataset_ids=dataset_ids,
            field_ids=field_ids,
        )

    def list_operators(self, scope: str = "REGULAR") -> Row:
        with self.db.connect() as conn:
            return {
                "operators": [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM operator_ref WHERE scope=? ORDER BY name", (scope,)
                    )
                    # Existing databases retain operators seeded by older versions.
                    if scope != "REGULAR" or row["name"] not in {"ts_ir", "vec_std_dev"}
                ]
            }

    def _datasets(
        self, expressions: Iterable[str], region: str | None = None, delay: int | None = None
    ) -> dict[str, str]:
        names = set()
        for expr in expressions:
            try:
                names.update(t for t in fastexpr.tokenize(expr) if t.isidentifier())
            except ValueError:
                continue
        if not names:
            return {}
        params: list[Any] = list(names)
        query = (
            "SELECT field_id,dataset_id FROM catalog_field_concepts c WHERE field_id IN ("
            + ",".join("?" for _ in names)
            + ")"
        )
        if region is not None or delay is not None:
            query += (
                " AND EXISTS (SELECT 1 FROM catalog_field_availability a "
                "WHERE a.field_id=c.field_id AND available=1"
            )
            for column, value in (("region", region), ("delay", delay)):
                if value is not None:
                    query += f" AND {column}=?"
                    params.append(value)
            query += ")"
        with self.db.connect() as conn:
            return dict(conn.execute(query, params))

    def validate_expressions(
        self,
        expressions: Sequence[str],
        fields: Iterable[str | Row] | None = None,
        multi_field: bool = True,
    ) -> Row:
        known = set(self._datasets(expressions))
        for field in fields or ():
            name = field if isinstance(field, str) else field.get("id") or field.get("field_id")
            if name:
                known.add(name)
        registry = {}
        for row in self.list_operators()["operators"]:
            name, sig = row["name"], row["signature"]
            if name in fastexpr.SIGNATURES:
                registry[name] = fastexpr.SIGNATURES[name]
            else:
                registry[name] = (
                    sig.partition("(")[2].rpartition(")")[0] if "(" in sig else sig
                )
        return {"results": fastexpr.validate_batch(expressions, known, registry, multi_field)}

    def expression_budget(
        self, expression: str, region: str | None = None, delay: int | None = None
    ) -> Row:
        mapping = self._datasets([expression], region, delay)
        return fastexpr.compute_expression_budget(expression, field_datasets=mapping)

    def expand_templates(
        self,
        templates: Sequence[str],
        field_ids: Sequence[str],
        field2_ids: Sequence[str] | None = None,
        fields: Iterable[str | Row] | None = None,
        max_combos: int = 100,
        sample: int = 100,
    ) -> Row:
        expressions = fastexpr.expand_templates(templates, field_ids, field2_ids, max_combos)
        return {
            "total": len(expressions),
            **self.validate_expressions(expressions[: max(0, sample)], fields),
        }

    def list_saved_templates(self) -> Row:
        with self.db.connect() as conn:
            return {
                "templates": [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM saved_templates ORDER BY updated_at DESC"
                    )
                ]
            }

    def save_template(self, name: str, template_text: str, description: str = "") -> Row:
        now = time.time()
        with self.db.connect() as conn:
            return dict(
                conn.execute(
                    """
                INSERT INTO saved_templates(name,template_text,description,created_at,updated_at)
                VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
                template_text=excluded.template_text, description=excluded.description,
                updated_at=excluded.updated_at RETURNING *
            """,
                    (name, template_text, description, now, now),
                ).fetchone()
            )

    def delete_template(self, template_id: int) -> bool:
        with self.db.connect() as conn:
            return bool(
                conn.execute("DELETE FROM saved_templates WHERE id=?", (template_id,)).rowcount
            )
