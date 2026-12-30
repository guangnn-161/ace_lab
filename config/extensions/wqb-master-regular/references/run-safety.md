# Master Regular Run Safety & Recovery

## Non-Negotiable Boundaries

- **ZERO auto-submit**: `/submit` and `/submission-hub/review/*/confirm` are permanently blocked across proxies, permissions, and Master Regular (`ZERO_AUTO_SUBMIT`). Only a human submits on WorldQuant BRAIN.
- Route live actions through pending writes in Approvals and follow the active Auto-Approve policy. A feed preview or stage is local and costs zero simulations.
- **No blind retries**: On `RECONCILE_REQUIRED` or missing POST replies, never repost. Propose `ace_lab_master_propose_reconcile` to settle the receipt via read-only checks.

## Multi-Sim Packing and Trial Ledger

Use the default `sim_batch_size=10` and `sim_concurrency=10`. ACE Lab packs matching settings into requests of up to 10 alphas. AIMD reduces concurrent requests on throttling and ramps back up after clean completions. Use `batch_size` / `concurrency` only for an explicit user override.

The `sim_trial_ledger` enforces zero duplicates per setting with `UNIQUE(owner, experiment_kind, canonical_ast_hash, effective_settings_hash)`. Three layers use that identity:

1. Formula generation filters known staged and historical trials.
2. Staging excludes duplicate formula/settings pairs in the incoming draft and across runs.
3. Dispatch atomically claims each pair before sending. The claim is reusable if the request was never posted or was explicitly rejected.

The same canonical alpha can run under a different effective setting by default, and an explicit `allow_duplicates` override can permit a repeat where the native API exposes it.

## Error Code Recovery Matrix

| Code / State | Meaning | Exact Recovery Action |
|---|---|---|
| `WAITING_AUTH` | BRAIN session expired, account changed, or `data/options` cache not loaded | Check `ace_lab_lab_overview`. Ask human to sign in/renew the same BRAIN account if expired; if session is ok and catalog snapshot is empty, quote `CATALOG` and call `ace_lab_master_propose_catalog_refresh`; once valid, call `ace_lab_master_propose_resume`. |
| `SNAPSHOT_MISSING` | Local catalog snapshot missing for target scope | Build `CATALOG` selection in `ace_lab_master_quote`, then call `ace_lab_master_propose_catalog_refresh`. Do NOT guess field names. |
| `QUOTE_STALE` | Revision, scope, eligibility, or catalog drifted after quoting | Call `ace_lab_master_run` for latest `revision`, rerun `ace_lab_master_preflight`, and call `ace_lab_master_quote` again. |
| `REVISION_CONFLICT` | Stale `expected_revision` or reused `request_id` with different payload | Re-read `ace_lab_master_run`, use the current `revision`, and generate a fresh unique `request_id`. |
| `RECONCILE_REQUIRED` | Ambiguous remote POST outcome; receipt awaits read-only check | Inspect `receipts` in `ace_lab_master_run`, then call `ace_lab_master_propose_reconcile` with that `receipt_id`. Never repost. |
| `BUDGET_EXHAUSTED` | `send_used == send_cap` or `catalog_used == catalog_cap` | Lower `proposal_cap` / inspect existing candidates & evidence, or ask human before creating a new capped run. Cumulative spend never resets on strategy switch. |
| `ZERO_AUTO_SUBMIT` | Forbidden submit/check_submission key or URL detected | Remove forbidden keys/paths immediately and keep staging human-only. |
| `TRACK_BLOCKED` | Track prerequisite missing (e.g. mixed datasets for `ATOM`) | Keep `REGULAR` candidates separate or satisfy the track requirement cleanly. |

## Track Readiness Rules

- **`REGULAR`**: Native checks pass plus verified numeric Self and Prod correlations (`|r| < 0.70`). Inapplicable Power Pool checks being absent never lock `REGULAR`-only candidates.
- **`POWER_POOL`**: FastExpr only; `net_ops <= 8` (`ts_backfill` and `group_backfill` are free — never double-subtract); `<= 3` distinct non-grouping fields; Sharpe >= 1.0; theme verified; PP corr `< 0.50`; trimmed description >= 100 characters for `PURE_PP`.
- **`ATOM`**: Single dataset enforced offline (`same_dataset_only`). Live Atom rules stay `estimate-only` until authoritative proof exists.
