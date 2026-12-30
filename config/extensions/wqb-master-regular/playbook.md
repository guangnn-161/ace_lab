# Master Regular Orchestration Playbook

Use this playbook for all Regular, Power Pool, and Atom workflows. Check [payload recipes](references/payload-recipes.md) for exact JSON shapes and [run safety](references/run-safety.md) for error recovery and track rules.

## 1. Situational awareness (read-only)

1. Call `ace_lab_lab_overview` once to confirm BRAIN session validity, embedded Quant Engine status, pending approvals, and active Master runs.
2. Call `ace_lab_master_strategies` when you need the run-controller choices and their `params_schema`. Select formula families through `spec.strategy` in the feed.
3. Call `ace_lab_master_runs` and `ace_lab_master_run({"run_id":"..."})` to read `revision`, `state`, `scopes`, `remaining` (`send`, `catalog`), `pending_intent`, `blockers`, and `next_actions`.
4. Read run tables as needed: `ace_lab_master_candidates`, `ace_lab_master_evaluations`, `ace_lab_master_terms`, `ace_lab_master_lineage`, `ace_lab_master_rounds`, and `ace_lab_master_evidence`.

## 2. Draft & reuse locally (0 BRAIN spend)

1. Create a draft with `ace_lab_master_create_run` using a unique `request_id` and full 13-field `Scope` entries. Choose one track: `REGULAR`, `POWER_POOL`, or `ATOM`.
2. Preview `ace_lab_master_feed(..., spec={...})` with `preview: true`. Leave `dataset_ids` and `field_ids` empty for local catalog discovery unless pinned. Start with `strategy: auto`, `count: 60`, `max_ops: 6`, `single_dataset: true`, and `underutilized_only: true`. Use `max_ops >= 9` for `composite` where the track permits it.
3. Reuse existing evaluations via `ace_lab_master_import_history` (`dry_run: true` first, then `dry_run: false`). Ordinary sims enter as `IMPORTED_SIGNAL` terms without faking Gen1 lineage.
4. Stage through the same feed with `preview: false`. Tune constraints and target 60–100 candidates in multiples of 10. Use the returned `revision` on the next mutation. Optionally set `policy.auto_feed_spec` to refill an empty queue on start or resume within the remaining budget.
5. Run `ace_lab_master_preflight` to inspect `cache_hits`, `excluded`, and `fresh` counts with zero remote requests.
6. Only when `ready: true`, call `ace_lab_master_quote` to seal a quote (`ROUND`, `VERIFY`, or `CATALOG`). A quote is NEVER approval to spend.

## 3. Queue actions through Approvals

Queue one action with a `propose` tool. Check its receipt and report the approval ID if it is pending.

- `ace_lab_master_propose_start` — start one quoted `ROUND`
- `ace_lab_master_propose_pause` — drain and pause a `RUNNING` run
- `ace_lab_master_propose_resume` — recover `WAITING_AUTH`/`PAUSED` or launch the next quoted `ROUND`
- `ace_lab_master_propose_stop` — fence dispatch immediately while preserving receipts
- `ace_lab_master_propose_switch_strategy` — hot-swap engine at a round boundary while retaining history & terms
- `ace_lab_master_propose_reconcile` — resolve an uncertain receipt with GET-only checks
- `ace_lab_master_propose_verify` — run one quoted cross-context `VERIFY` round
- `ace_lab_master_propose_catalog_refresh` — run one capped `CATALOG` snapshot refresh

## 4. Packed dispatch & track separation

- ACE Lab coalesces matching settings into packs of up to 10 alphas per request (`sim_batch_size=10`) with up to 10 concurrent requests (`sim_concurrency=10`). AIMD backs off under throttling and increases slots as requests succeed. Use run policy `batch_size` / `concurrency` for explicit user overrides.
- Feed, staging, and dispatch share the `sim_trial_ledger` key. Use different effective settings for repeat trials of a formula and check `skipped_duplicates` before quoting.
- Keep tracks decoupled: absent inapplicable Power Pool checks never block a `REGULAR`-only candidate. `ATOM` stays estimate-only until authoritative live rules exist.
- ZERO auto-submit: never attempt submission or review confirmation (`ZERO_AUTO_SUBMIT`). Only a human submits outside ACE Lab.
