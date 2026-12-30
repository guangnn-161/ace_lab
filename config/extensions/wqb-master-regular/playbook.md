# Master Regular Orchestration Playbook

Use this playbook for all Regular, Power Pool, and Atom workflows. Check [payload recipes](references/payload-recipes.md) for exact JSON shapes and [run safety](references/run-safety.md) for error recovery and track rules.

## 1. Situational awareness (read-only)

1. Call `ace_lab_lab_overview` once to confirm BRAIN session validity, embedded Quant Engine status, pending approvals, and active Master runs.
2. Call `ace_lab_master_strategies` to inspect the 7 engines (`staged_batch`, `evolution`, `memetic`, `forge`, `closed_loop`, `rescue_tuner`, `transfer`) and their `params_schema`.
3. Call `ace_lab_master_runs` and `ace_lab_master_run({"run_id":"..."})` to read `revision`, `state`, `scopes`, `remaining` (`send`, `catalog`), `pending_intent`, `blockers`, and `next_actions`.
4. Read run tables as needed: `ace_lab_master_candidates`, `ace_lab_master_evaluations`, `ace_lab_master_terms`, `ace_lab_master_lineage`, `ace_lab_master_rounds`, and `ace_lab_master_evidence`.

## 2. Draft & reuse locally (0 BRAIN spend)

1. Create a draft with `ace_lab_master_create_run` using a unique `request_id` and full 13-field `Scope` entries. Choose one track: `REGULAR`, `POWER_POOL`, or `ATOM`.
2. Screen compatible catalog fields with `ace_lab_master_feed` (`preview: true` first). Honor `Platform Virgin` / `UNKNOWN` / `Locally Untested` tags and `same_dataset_only` for `ATOM`.
3. Reuse existing evaluations via `ace_lab_master_import_history` (`dry_run: true` first, then `dry_run: false`). Ordinary sims enter as `IMPORTED_SIGNAL` terms without faking Gen1 lineage.
4. Stage candidate expressions with `ace_lab_master_stage_candidates`. Every mutating `edit` increments `revision` — re-read `revision` or use the returned value on the next call.
5. Run `ace_lab_master_preflight` to inspect `cache_hits`, `excluded`, and `fresh` counts with zero remote requests.
6. Only when `ready: true`, call `ace_lab_master_quote` to seal a quote (`ROUND`, `VERIFY`, or `CATALOG`). A quote is NEVER approval to spend.

## 3. Request human approval (`propose` tools only)

Queue one reviewed action and stop for human decision in the Approvals rail:

- `ace_lab_master_propose_start` — start one quoted `ROUND`
- `ace_lab_master_propose_pause` — drain and pause a `RUNNING` run
- `ace_lab_master_propose_resume` — recover `WAITING_AUTH`/`PAUSED` or launch the next quoted `ROUND`
- `ace_lab_master_propose_stop` — fence dispatch immediately while preserving receipts
- `ace_lab_master_propose_switch_strategy` — hot-swap engine at a round boundary while retaining history & terms
- `ace_lab_master_propose_reconcile` — resolve an uncertain receipt with GET-only checks
- `ace_lab_master_propose_verify` — run one quoted cross-context `VERIFY` round
- `ace_lab_master_propose_catalog_refresh` — run one capped `CATALOG` snapshot refresh

## 4. Engine rotation & track separation

- Rotate intentionally: `staged_batch` (screen/invert) -> `forge` (broad dataset sweep) -> `memetic` (combine verified `IMPORTED_SIGNAL` terms) -> `evolution` (TPE/MAP/path-relink) -> `rescue_tuner` (repair turnover/drawdown/sub-universe) -> `closed_loop` (sensitivity/ablation) -> `transfer` (cross-region/universe verify).
- Keep tracks decoupled: absent inapplicable Power Pool checks never block a `REGULAR`-only candidate. `ATOM` stays estimate-only until authoritative live rules exist.
- ZERO auto-submit: never attempt submission or review confirmation (`ZERO_AUTO_SUBMIT`). Only a human submits outside ACE Lab.
