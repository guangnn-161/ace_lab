"""Owner-scoped local alpha index. Only a submission-check refresh confers official evidence."""
import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import nullcontext
from datetime import datetime

from ..governance.auto_approve import zero_auto_submit
from . import fastexpr

# These legacy snapshots have no account column. Never infer one from a login or matching ID.
LEGACY_OWNER = "@LEGACY_UNSCOPED"
RESULTS = ("PASS", "FAIL", "PENDING", "ERROR", "WARNING", "OTHER")
STATUSES = ("UNSUBMITTED", "SUBMITTED", "ACTIVE")
DEFAULT_TTL = 86400
SORTS = {"updated_at", "created_at", "synced_at", "evidence_at", "alpha_id", "sharpe", "fitness",
         "turnover", "returns", "margin", "drawdown", "self_corr", "prod_corr", "powerpool_corr",
         "theme_multiplier", "status", "region", "delay"}
KEY = "owner=? AND alpha_id=?"
FRESHNESS = "CASE WHEN COALESCE(evidence_at,synced_at,0) < ? THEN 'stale' ELSE freshness END"
# Only inspect the larger legacy evidence blob when no indexed checks exist.
PASSED_GATE_SQL = """passed_gate = 1 AND NOT COALESCE(
    (SELECT max(c.result IN ('FAIL','ERROR','PENDING')) FROM alpha_checks c
     WHERE c.owner=sim_results.alpha_owner AND c.alpha_id=sim_results.alpha_id),
    EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(evidence_json) THEN evidence_json END,
                                   '$.submission_tests') t
            WHERE t.type='object' AND upper(trim(coalesce(nullif(t.value->>'result',''), t.value->>'status')))
                  IN ('FAIL','ERROR','PENDING'))
)"""


def timestamp(value):
    try:
        return float(value) if isinstance(value, (float, int)) else datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _number(v):
    try:
        if not isinstance(v, bool) and math.isfinite(float(v)):
            return float(v)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _code(value):
    if isinstance(value, dict):
        value = value.get("code") or value.get("expression") or value.get("formula")
    return value.strip() if isinstance(value, str) else ""


def _scalar(value):
    if isinstance(value, (float, int)):
        return _number(value)
    return None if value is None else str(value)


def extract_checks(raw):
    """Keep distinct evidence, including conflicting results for the same test."""
    checks = []
    for block in (raw.get("is"), raw.get("inSample"), raw):
        entries = block.get("checks") if isinstance(block, dict) else None
        if not isinstance(entries, list):
            continue
        for check in entries:
            if not isinstance(check, dict):
                checks.append({"result": "OTHER"})
            else:
                result = str(check.get("result") or check.get("status") or "").strip().upper()
                item = {**check, "result": result}
                if item not in checks:
                    checks.append(item)
    return checks


def _expressions(raw):
    formula = _code(raw.get("regular") or raw.get("formula") or raw.get("expression") or raw.get("code"))
    selection, combo = _code(raw.get("selection")), _code(raw.get("combo"))
    if not selection and " -> " in formula:
        selection, combo = formula.split(" -> ", 1)
    sup = selection or combo or fastexpr.is_super_expression(formula, raw.get("type") or raw.get("alpha_type"))
    return {"formula": formula or (f"{selection} -> {combo}" if selection and combo else None),
                "selection": selection or None, "combo": combo or None, "alpha_type": "SUPER" if sup else "REGULAR"}


def _fields(conn, key, record):
    parts = [record.get("selection"), record.get("combo")] if record["alpha_type"] == "SUPER" else []
    names = set()
    for expr in filter(None, parts if any(parts) else [record.get("formula")]):
        names.update(fastexpr.compute_expression_budget(expr)["fields"])
        if parts:
            names.update(re.findall(r"""in\(\s*datafields\s*,\s*["']([\w.]+)["']""", expr, re.IGNORECASE))
            names.difference_update(("own", "alpha", "datafields", "datasets", "datacategories"))
    conn.execute(f"DELETE FROM alpha_fields WHERE {KEY}", key)
    if names:
        catalog = conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_field_concepts'").fetchone()
        lookup = "(SELECT dataset_id FROM catalog_field_concepts WHERE field_id=?3)" if catalog else "NULL"
        conn.executemany(f"INSERT INTO alpha_fields VALUES (?,?,?,{lookup})", [(*key, n) for n in names])


class AlphaStore:
    def __init__(self, db, *, ttl=DEFAULT_TTL):
        self.db = db
        self.ttl = ttl

    def _connect(self):
        return nullcontext(self.db) if isinstance(self.db, sqlite3.Connection) else self.db.connect()

    def lineage(self, owner, alpha_id, *, source, job_id=None, run_id=None, round_no=None,
                candidate_id=None, parent_alpha_id=None, trial_id=None, recorded_at=None):
        parts = (job_id, run_id, round_no, candidate_id, parent_alpha_id, trial_id, source)
        digest = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        with self._connect() as conn:
            conn.execute("INSERT INTO alpha_lineage VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                         "ON CONFLICT(owner,alpha_id,lineage_key) DO NOTHING",
                         (owner, alpha_id, digest, *parts, recorded_at if recorded_at is not None else time.time()))

    def upsert(self, owner, raw, *, source, official=False, synced_at=None, evidence_at=None):
        aid = str(raw.get("id") or raw.get("alpha_id") or "").strip()
        if not aid:
            raise ValueError("Missing alpha ID")
        key = (owner, aid)
        now = time.time() if synced_at is None else synced_at
        at = now if evidence_at is None else evidence_at
        stats = raw.get("is") or raw.get("inSample") or {}
        settings = raw.get("settings") or {}
        stats = stats if isinstance(stats, dict) else {}
        settings = settings if isinstance(settings, dict) else {}
        checks = extract_checks(raw)
        with self._connect() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            old = dict(conn.execute(f"SELECT * FROM alpha_records WHERE {KEY}", key).fetchone() or {})
            record = old.copy()
            expr = _expressions(raw)
            metadata = {**expr, **{k: settings.get(k, raw.get(k)) for k in
                        ("region", "universe", "delay", "neutralization", "decay", "truncation", "test_period")}}
            metadata["test_period"] = settings.get("testPeriod") or metadata["test_period"]
            if old and not any(expr[k] for k in ("selection", "combo", "formula")):
                metadata.pop("alpha_type")
            for k in ("sharpe", "fitness", "turnover", "returns", "margin", "drawdown",
                      "sub_universe_sharpe", "two_year_sharpe"):
                metadata[k] = _number(stats.get(k, raw.get(k)))
            status = str(raw.get("status") or "").upper()
            if status in STATUSES:
                metadata["status"] = status
            newer = now >= (old.get("synced_at") or 0)
            meta = json.loads(old.get("raw_meta_json") or "{}")
            previous = meta.get("latest_evidence", old.get("evidence_at") or 0)
            if official and old.get("freshness") == "official" and at < previous:
                return aid
            for k, v in metadata.items():
                if v is not None and v != "" and (newer or record.get(k) is None):
                    record[k] = v
            record.setdefault("status", "UNKNOWN")
            created = timestamp(raw.get("dateCreated") or raw.get("createdAt") or raw.get("created_at"))
            record["created_at"] = created or record.get("created_at") or now
            record.update(owner=owner, alpha_id=aid, synced_at=max(now, old.get("synced_at") or 0),
                          updated_at=max(now, old.get("updated_at") or 0))
            if record.get("selection"):
                meta["datasets"] = re.findall(
                    r"""in\(\s*datasets\s*,\s*["']([\w.]+)["']""", record["selection"], re.IGNORECASE
                )
            record["raw_meta_json"] = json.dumps(meta)
            record.setdefault("freshness", "cached")
            record.setdefault("source", source)
            # A listing can refresh scope/status, never an official check or its TTL.
            was_official = old.get("freshness") == "official"
            accepted = (official and not was_official) or (
                (official or not was_official) and at >= previous
            )
            if accepted:
                for k in ("self_corr", "prod_corr", "powerpool_corr"):
                    value = _number(raw.get(k))
                    if value is not None:
                        record[k] = value
                if checks:
                    record.update(source=source, evidence_at=at, freshness="official" if official else "cached")
                elif not old.get("evidence_at") and newer:
                    record["source"] = source
            cols = list(record)
            updates = ",".join(f"{k}=excluded.{k}" for k in cols if k not in ("owner", "alpha_id"))
            conn.execute(f"INSERT INTO alpha_records ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
                         f"ON CONFLICT(owner,alpha_id) DO UPDATE SET {updates}", tuple(record.values()))
            if not old or any(record.get(k) != old.get(k) for k in expr):
                _fields(conn, key, record)
            if accepted:
                self._merge_checks(conn, key, checks, raw, record, at, source, official, meta)
            return aid

    @staticmethod
    def _merge_checks(conn, key, checks, raw, record, at, source, official, meta):
        from .simulate import _gate_verdict, extract_check_summary

        summary = extract_check_summary(checks)
        verified = meta.setdefault("verified", {})
        if checks:
            meta["latest_evidence"] = at
        if official:
            if "checks" in raw or checks:
                meta["checks_unavailable"] = not checks
            for column in ("self_corr", "prod_corr"):
                if _number(raw.get(column)) is not None:
                    verified[column] = at
                elif column in raw and raw[column] is not None:
                    verified.pop(column, None)
        # Collapse repeated names conservatively, including malformed or unnamed tests.
        chosen = {}
        severity = ("PASS", "WARNING", "OTHER", "PENDING", "ERROR", "FAIL")
        for i, check in enumerate(checks):
            name = str(check.get("name") or check.get("test") or f"CHECK_{i}").upper()
            result = str(check.get("result") or check.get("status") or "").strip().upper()
            result = result if result in RESULTS else "OTHER"
            if name not in chosen or severity.index(result) >= severity.index(chosen[name][0]):
                chosen[name] = (result, check)
        for name, (result, check) in chosen.items():
            value = _scalar(check.get("value"))
            conn.execute("INSERT OR REPLACE INTO alpha_checks VALUES (?,?,?,?,?,?,?,?,?)",
                         (*key, name, result, value, _scalar(check.get("limit", check.get("limit_val"))),
                          _scalar(check.get("message")), at, source))
            column = {"SELF_CORRELATION": "self_corr", "PROD_CORRELATION": "prod_corr",
                      "POWER_POOL_CORRELATION": "powerpool_corr", "LOW_SUB_UNIVERSE_SHARPE": "sub_universe_sharpe",
                      "LOW_2Y_SHARPE": "two_year_sharpe"}.get(name)
            if column and _number(raw.get(column)) is None and _number(value) is not None:
                record[column] = float(value)
                if official and column in ("self_corr", "prod_corr") and result in ("PASS", "WARNING"):
                    verified[column] = at
                conn.execute(f"UPDATE alpha_records SET {column}=? WHERE {KEY}", (record[column], *key))
            for attr, kind in (("themes", "THEME"), ("pyramids", "PYRAMID"), ("competitions", "COMPETITION")):
                entries = check.get(attr)
                if not isinstance(entries, list) or result != "PASS":
                    continue
                for item in entries:
                    if isinstance(item, dict) and (ident := item.get("id") or item.get("name")):
                        conn.execute("INSERT OR REPLACE INTO alpha_themes VALUES (?,?,?,?,?,?)",
                                     (*key, kind, str(ident), item.get("name"), _number(item.get("multiplier"))))
        counts = dict(conn.execute(f"SELECT result,count(*) FROM alpha_checks WHERE {KEY} GROUP BY result", key))
        if official and checks:
            # Partial refreshes retain omitted checks. Use the same merged verdicts for both tables.
            merged = [{"name": name, "result": result} for name, result in conn.execute(
                f"SELECT name,result FROM alpha_checks WHERE {KEY}", key)]
            rows = conn.execute("SELECT id,sharpe,fitness FROM sim_results WHERE alpha_owner=? AND alpha_id=?",
                                key).fetchall()
            for row_id, sharpe, fitness in rows:
                failed, gate, reasons = _gate_verdict(sharpe, fitness, merged)
                conn.execute("UPDATE sim_results SET tests_failed=?, passed_gate=?, gate_reasons=? WHERE id=?",
                             (failed, gate, json.dumps(reasons), row_id))
        passed = (bool(counts) and record["freshness"] == "official" and not meta.get("checks_unavailable")
                  and not counts.keys() - {"PASS", "WARNING"})
        passed = passed and all(k in verified and record.get(k) is not None and abs(record[k]) < .7
                                for k in ("self_corr", "prod_corr"))
        # A partial refresh must not renew an older correlation or omitted official check.
        evidence_at = record.get("evidence_at")
        if official and record["freshness"] == "official" and evidence_at is not None:
            times = meta.setdefault("check_times", {})
            times.update(dict.fromkeys(chosen, at))
            if checks or "checks" in raw or not any(k in raw for k in ("self_corr", "prod_corr")):
                meta["complete_checks"] = bool(chosen) and len(chosen) == sum(counts.values()) and all(
                    c.get("name") or c.get("test") for c in checks
                )
            latest = meta.get("latest_evidence", evidence_at)
            evidence_at = min([latest, *times.values(), *verified.values()])
            meta["latest_evidence"] = max([latest, *verified.values()])
        conn.execute("UPDATE alpha_records SET n_pass=?,n_fail=?,n_pending=?,n_error=?,n_warning=?,"
                     "raw_meta_json=?,evidence_at=?,"
                     f"all_checks_pass=?,theme_multiplier=coalesce(?,theme_multiplier) WHERE {KEY}",
                     (*(counts.get(k, 0) for k in RESULTS[:-1]), json.dumps(meta), evidence_at,
                      int(passed), summary["theme_multiplier"], *key))

    def query(self, owner, *, dataset=None, field=None, theme=None, check_result=None, search=None,
              freshness=None, sort_by="updated_at", sort_dir="desc", limit=50, offset=0, **filters):
        if sort_by not in SORTS or sort_dir.lower() not in ("asc", "desc"):
            raise ValueError("Unsupported alpha ordering")
        clauses, args = ["a.owner=?"], [owner]
        for k, v in filters.items():
            if k not in ("status", "alpha_type", "region", "universe", "delay"):
                raise ValueError("Unsupported alpha filter")
            if v is not None and v != "":
                clauses.append(f"a.{k}=? COLLATE NOCASE")
                args.append(v)
        cutoff = time.time() - self.ttl
        if freshness:
            clauses.append(f"({FRESHNESS})=?")
            args.extend((cutoff, freshness))
        def related(table, cond):
            return f"EXISTS(SELECT 1 FROM {table} x WHERE x.owner=a.owner AND x.alpha_id=a.alpha_id AND ({cond}))"

        parts = []
        for column, value in (("dataset_id", dataset), ("field_id", field)):
            if value:
                parts.append(f"{column}=? COLLATE NOCASE")
                args.append(value)
        if dataset and not field:
            clauses.append("(" + related("alpha_fields", parts[0]) +
                           " OR EXISTS(SELECT 1 FROM json_each(a.raw_meta_json,'$.datasets') WHERE value=? COLLATE NOCASE))")
            args.append(dataset)
        elif parts:
            clauses.append(related("alpha_fields", " AND ".join(parts)))
        if theme:
            clauses.append(related("alpha_themes", "theme_key=? COLLATE NOCASE OR theme_name=? COLLATE NOCASE"))
            args.extend([theme, theme])
        if check_result:
            clauses.append(related("alpha_checks", "result=?"))
            args.append(check_result.upper())
        if search:
            def matches(*cols):
                args.extend([search] * len(cols))
                return " OR ".join(f"instr(lower({c}),lower(?))>0" for c in cols)
            clauses.append("(" + " OR ".join([matches("a.alpha_id", "formula", "selection", "combo"),
                           related("alpha_fields", matches("field_id", "dataset_id")),
                           related("alpha_themes", matches("theme_key", "theme_name"))]) + ")")
        sql = " FROM alpha_records a WHERE " + " AND ".join(clauses)
        limit, offset = min(200, max(1, limit)), max(0, offset)
        with self._connect() as conn:
            total = conn.execute("SELECT count(*)" + sql, args).fetchone()[0]
            items = [self._public(dict(r), cutoff) for r in conn.execute(
                "SELECT a.*" + sql + f" ORDER BY a.{sort_by} {sort_dir} NULLS LAST,a.alpha_id LIMIT ? OFFSET ?",
                (*args, limit, offset))]
        return {"items": items, "total": total, "offset": offset, "limit": limit, "brain_calls": 0}

    @staticmethod
    def _public(row, cutoff):
        row.pop("raw_meta_json", None)
        stamp = row["evidence_at"] if row["evidence_at"] is not None else row["synced_at"]
        if (stamp or 0) < cutoff:
            row["freshness"] = "stale"
        row["all_checks_pass"] = bool(row["all_checks_pass"]) and row["freshness"] == "official"
        return row

    def dossier(self, owner, alpha_id):
        key = (owner, alpha_id)
        with self._connect() as conn:
            row = conn.execute(f"SELECT * FROM alpha_records WHERE {KEY}", key).fetchone()
            if not row:
                raise KeyError(alpha_id)
            meta = json.loads(row["raw_meta_json"] or "{}")
            datasets = set(meta.get("datasets", []))
            data = self._public(dict(row), time.time() - self.ttl)
            def children(table):
                return [dict(c) for c in conn.execute(f"SELECT * FROM {table} WHERE {KEY} ORDER BY rowid", key)]
            checks = children("alpha_checks")
            fields = children("alpha_fields")
            themes = children("alpha_themes")
            data["lineage"] = children("alpha_lineage")
        counts = dict.fromkeys(RESULTS, 0)
        tests = []
        for c in checks:
            counts[c["result"] if c["result"] in counts else "OTHER"] += 1
            test = {"name": c["name"], "result": c["result"], "value": c["value"], "limit": c["limit_val"]}
            if c["message"]:
                test["message"] = c["message"]
            tests.append(test)
        for kind, attr in (("THEME", "themes"), ("PYRAMID", "pyramids"), ("COMPETITION", "competitions")):
            data[attr] = [dict(name=t["theme_name"], multiplier=t["multiplier"],
                               **({"id": t["theme_key"]} if kind != "PYRAMID" else {}))
                          for t in themes if t["kind"] == kind]
        # Research telemetry permits warnings. Dispatch requires a complete official PASS set.
        times = meta.get("check_times", {})
        data["dispatch_checks_pass"] = (
            data["all_checks_pass"] and bool(tests) and meta.get("complete_checks", True)
            and len(tests) == data["n_pass"] == len(times)
            and data["evidence_at"] is not None and data["evidence_at"] <= time.time()
            and len(set(times.values())) == 1
            and all(c["result"] == "PASS" and c["evidence_at"] is not None
                    and c["evidence_at"] == times.get(c["name"])
                    and data["evidence_at"] <= c["evidence_at"] <= time.time() for c in checks)
        )
        return dict(data, fields=sorted(f["field_id"] for f in fields),
                    datasets=sorted(datasets | {f["dataset_id"] for f in fields if f["dataset_id"]}),
                    submission_tests=tests, test_counts=counts, expression=data["formula"],
                    brain_calls=0, zero_auto_submit=zero_auto_submit(self.db))
