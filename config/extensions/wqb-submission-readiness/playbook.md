# Submission Readiness Review Playbook

ZERO auto-submit. Only a human may submit an alpha on WorldQuant BRAIN. Read [the human submission checklist](references/submission-checklist.md) and separate missing evidence from failed checks.

1. Call `ace_lab_lab_overview` and confirm the candidate's track (`REGULAR`, `POWER_POOL`, `ATOM`, or `SUPER`) and dated account scope (`region`, `delay`, `universe`, `neutralization`).
2. Pull track evidence via `ace_lab_master_evidence({"run_id":"..."})` for Regular-family runs or `ace_lab_super_evidence({"run_id":"..."})` for SuperAlpha runs. Inspect `ace_lab_master_evaluations` / `ace_lab_super_evaluations` for exact metrics and check statuses.
3. Verify each track **independently** — never cross-block:
   - **`REGULAR`**: Native checks PASS plus fresh numeric Self & Prod correlations (`|r| < 0.70`). Absent inapplicable Power Pool checks NEVER lock a `REGULAR`-only candidate.
   - **`POWER_POOL`**: FastExpr, `net_ops <= 8` (`ts_backfill`/`group_backfill` free), `<= 3` non-grouping fields, Sharpe >= 1.0, theme verified, PP corr `< 0.50`, and description >= 100 trimmed characters for `PURE_PP`.
   - **`ATOM`**: Single dataset enforced (`same_dataset_only`). Live Atom eligibility remains `estimate-only` until verified from authoritative BRAIN rules.
   - **`SUPER`**: Valid `SELECTION` (>= 10 components) + valid `COMBO` (no `group_*`, only 13 `STAT_MEMBERS`), correlation checks, and local `source_sensitivity` concentration audit.
4. Check staleness: any correlation or eligibility report tied to an older expression version or different scope counts as **missing**, not passed.
5. Output one concise readiness table marking each requirement `PASS`, `FAIL`, or `MISSING` with date & run ID. If everything passes, label `"ready for human decision"`. Only a human can authorize final dispatch.

## Submission co-pilot

For REGULAR, POWER_POOL or ATOM, read `ace_lab_hub_overview` for the region. Queue `ace_lab_hub_propose_stage` with the idea rationale. Wait for a human to approve in **Approvals** and check the receipt before proposing a preview with `ace_lab_hub_propose_review`.

After preview approval, verify the sealed batch, alpha IDs, track, quota and blockers. Copy the batch ID and both hashes into `ace_lab_hub_propose_dispatch`. Stop there. In **Approvals**, only a human can click **Review & Approve Submit** and then **Confirm Final Dispatch**. If the pool changed, request a fresh preview. Never retry an ambiguous dispatch. Ask the researcher to reconcile it.

## Passed alpha triage

Call `ace_lab_alpha_leaderboard` first, separately for `POWER_POOL`, `REGULAR`, `ATOM`, and `SUPER`. Never combine tracks. The default `h_margin_turn` favors high margin and low turnover. A `CONFLICT` caps H-Score at 45 and grade at C. Review the reasons with a human. ZERO auto-submit.

Check each finalist's tests, yearly stats and PnL diagnostics with `ace_lab_alpha_dossier`, then compare date-aligned cached PnL with `ace_lab_local_pnl_corr` (SQLite-first, 0 BRAIN calls). Mark missing dates as missing evidence. Local pairwise correlations cannot replace required Self or Prod checks.

ACE Lab Quant DB (quant.db) is the single source of truth. Never script raw `.db` queries or dump raw BRAIN JSON or PnL caches into `work/`. Default to a Markdown table, JSON or `ace_lab_propose_note`. Only generate `.xlsx`, invoke spreadsheet plugins or run LibreOffice/workbook-render QA if the user explicitly requests an Excel file.

- In **Portfolio & Ops → Alpha Rankings**, a human can click **Sync Unsubmitted** to import passing alphas, then **Check Corr & PnL** to refresh correlations and ISO-dated PnL in SQLite for review. Neither action submits alphas.
