"""Durable trial identity shared by generation, staging and Regular dispatch."""

import hashlib
import json
import re
import time
from contextlib import contextmanager

from .typed_ast import canonical_ast_hash
from .typed_ast import core_hash as structural_hash


def _settings_json(settings):
    from .simulate import _normalize_sim_settings

    return json.dumps(_normalize_sim_settings(settings), sort_keys=True, separators=(",", ":"))


def canonical_settings_hash(settings: dict) -> str:
    return hashlib.sha256(_settings_json(settings).encode()).hexdigest()


def scope_settings(scope):
    from .simulate import _normalize_sim_settings

    return _normalize_sim_settings(
        {
            **json.loads(scope["settings_json"]),
            **{k: scope[k] for k in ("instrument", "region", "delay", "universe")},
        }
    )


class TrialLedger:
    def __init__(self, db):
        self.db = db

    def seed_from_history(self, owner: str | None = None) -> int:
        count = 0
        with self.db.connect() as conn:
            for row in conn.execute(
                """
                SELECT s.*, c.expression, e.alpha_id, e.status
                FROM mr_evaluations e JOIN mr_candidates c ON c.owner=e.owner AND c.id=e.candidate_id
                JOIN mr_run_scopes s ON s.owner=e.owner AND s.id=e.scope_id
                WHERE (? IS NULL OR e.owner=?)
                AND NOT EXISTS (SELECT 1 FROM sim_trial_ledger l
                    WHERE l.owner=e.owner AND l.alpha_id=e.alpha_id AND l.alpha_id!='')
            """,
                (owner, owner),
            ):
                count += self._insert(
                    conn,
                    row["owner"],
                    "REGULAR",
                    row["expression"],
                    scope_settings(row),
                    row["run_id"],
                    "mr_evaluations",
                    None,
                    row["status"],
                    row["alpha_id"],
                )[0]
            for row in conn.execute(
                """
                SELECT *, coalesce(nullif(alpha_owner,''),'local') AS owner FROM sim_results s
                WHERE expression!='' AND (? IS NULL OR coalesce(nullif(alpha_owner,''),'local')=?)
                AND NOT EXISTS (SELECT 1 FROM sim_trial_ledger l
                    WHERE l.owner=coalesce(nullif(s.alpha_owner,''),'local')
                    AND l.alpha_id=s.alpha_id AND l.alpha_id!='')
            """,
                (owner, owner),
            ):
                settings = {
                    k: row[k]
                    for k in ("region", "delay", "universe", "neutralization")
                    if row[k] != ""
                }
                if row["test_period"]:
                    settings["testPeriod"] = row["test_period"]
                try:
                    config = json.loads(row["configuration_json"])
                except ValueError:
                    config = {}
                if isinstance(config, dict):
                    settings.update(
                        config["settings"] if isinstance(config.get("settings"), dict) else config
                    )
                kind = "SUPER" if row["alpha_source"].upper() == "SUPER" else "REGULAR"
                try:
                    count += self._insert(
                        conn,
                        row["owner"],
                        kind,
                        row["expression"],
                        settings,
                        None,
                        "sim_results",
                        None,
                        "PASS" if row["passed_gate"] else "FAIL",
                        row["alpha_id"],
                    )[0]
                except (TypeError, ValueError, OverflowError):
                    # Legacy configuration blobs can contain non-simulation parameters.
                    continue
        return count

    def exists(self, owner, experiment_kind, expression_or_hash, settings) -> bool:
        return self.lookup_cached(owner, experiment_kind, expression_or_hash, settings) is not None

    def lookup_cached(self, owner, experiment_kind, expression_or_hash, settings) -> dict | None:
        key = expression_or_hash
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            key = canonical_ast_hash(key)
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM sim_trial_ledger WHERE owner=? AND experiment_kind=?
                AND canonical_ast_hash=? AND effective_settings_hash=? AND status!='UNSENT'
            """,
                (owner or "local", experiment_kind.upper(), key, canonical_settings_hash(settings)),
            ).fetchone()
            return dict(row) if row else None

    def claim(
        self,
        owner,
        experiment_kind,
        expression,
        settings,
        *,
        run_id=None,
        source="lab",
        core_hash=None,
    ) -> tuple[bool, dict]:
        with self.db.connect() as conn:
            return self._insert(
                conn,
                owner or "local",
                experiment_kind.upper(),
                expression,
                settings,
                run_id,
                source,
                core_hash,
                "CLAIMED",
                None,
            )

    @staticmethod
    def _insert(conn, owner, kind, expression, settings, run_id, source, core, status, alpha_id):
        now = int(time.time())
        encoded = _settings_json(settings)
        key = (
            owner,
            kind,
            canonical_ast_hash(expression),
            hashlib.sha256(encoded.encode()).hexdigest(),
        )
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO sim_trial_ledger(owner,experiment_kind,canonical_ast_hash,
                effective_settings_hash,core_hash,expression,settings_json,status,alpha_id,
                run_id,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
            (
                *key,
                core or structural_hash(expression),
                expression,
                encoded,
                status,
                alpha_id,
                run_id,
                source,
                now,
                now,
            ),
        )
        if not cursor.rowcount:
            cursor = conn.execute(
                """
                UPDATE sim_trial_ledger SET status=?,run_id=?,source=?,updated_at=?,alpha_id=?
                WHERE owner=? AND experiment_kind=? AND canonical_ast_hash=?
                AND effective_settings_hash=? AND status='UNSENT'
            """,
                (status, run_id, source, now, alpha_id, *key),
            )
        row = conn.execute(
            """
            SELECT * FROM sim_trial_ledger WHERE owner=? AND experiment_kind=?
            AND canonical_ast_hash=? AND effective_settings_hash=?
        """,
            key,
        ).fetchone()
        return bool(cursor.rowcount), dict(row)

    def record_result(self, claim_id, status, alpha_id=None) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE sim_trial_ledger SET status=?,alpha_id=?,updated_at=? WHERE id=?",
                (status, alpha_id, int(time.time()), claim_id),
            )

    def known_trials(self, owner):
        """Include pre-v2 staged expressions and equivalent scopes in other runs."""
        with self.db.connect() as conn:
            keys = set(
                map(
                    tuple,
                    conn.execute(
                        """
                SELECT canonical_ast_hash,effective_settings_hash FROM sim_trial_ledger
                WHERE owner=? AND experiment_kind='REGULAR' AND status!='UNSENT'
            """,
                        (owner,),
                    ),
                )
            )
            for row in conn.execute(
                """
                SELECT s.*,c.key_version,c.key_hash,c.expression FROM mr_run_candidates rc
                JOIN mr_candidates c ON c.owner=rc.owner AND c.id=rc.candidate_id
                JOIN mr_run_scopes s ON s.owner=rc.owner AND s.id=rc.scope_id
                WHERE rc.owner=? AND rc.state!='EXCLUDED'
            """,
                (owner,),
            ):
                key = (
                    row["key_hash"]
                    if row["key_version"] == "v2"
                    else canonical_ast_hash(row["expression"])
                )
                keys.add((key, canonical_settings_hash(scope_settings(row))))
            return keys

    @contextmanager
    def dispatch(self, claims):
        """Only release unposted or explicitly rejected work after an interrupted queue."""
        pending = set(claims)

        def posting(entries, attempted):
            if attempted:
                pending.difference_update(entries)
            else:
                pending.update(entries)

        try:
            yield posting
        finally:
            with self.db.connect() as conn:
                conn.executemany(
                    "UPDATE sim_trial_ledger SET status='UNSENT' WHERE id=? AND status='CLAIMED'",
                    ((claims[k],) for k in pending if k in claims),
                )
