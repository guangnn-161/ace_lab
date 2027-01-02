# Research workflow

Use before starting any Regular, Power Pool, Atom, or SuperAlpha study. Bring a dated field or cohort definition, exact `(region, delay, universe, neutralization)` scope, and falsification criteria.

1. Call `ace_lab_lab_overview` once and `ace_lab_get_project({})` to confirm session validity, active Master Regular / Master SuperAlphas runs, pending approvals, and project counts. List existing notes with `ace_lab_list_notes({"limit":20})` and read prior registrations via `ace_lab_read_note`.
2. Complete [the registration](references/hypothesis-template.md) before opening or tuning outcomes. Freeze baseline settings, costs, track (`REGULAR`, `POWER_POOL`, `ATOM`, or `SUPER`), and holdout boundaries.
3. Hand off execution cleanly to the specialized skill:
   - Catalog discovery in `wqb-data-discovery` uses `ace_lab_master_feed` with `dataset_ids: []`, `field_ids: []`, and `spec: {underutilized_only: true, min_coverage: 0.60, field_novelty: "any"}` when no IDs are pinned.
   - Typed formula constraints and Power Pool complexity in `wqb-fastexpr-architect`
   - Unified Regular-family runs: `wqb-master-regular`
   - Unified SuperAlpha runs: `wqb-master-super`
   - For `ace-webview-research`, follow this policy. Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead.
4. Record the hypothesis draft via `ace_lab_propose_note` (if writable) or return text only when read-only. Never alter a prediction silently — open a new versioned hypothesis.

## Compare passing alphas

Always filter and rank passed alphas with `ace_lab_alpha_leaderboard` first. Keep `POWER_POOL`, `REGULAR`, `ATOM`, and `SUPER` strictly separate. The default `h_margin_turn` prioritizes high margin and low turnover. Flag `CONFLICT` for human review (H-Score <=45, grade C). Bot Auto-Submit is OFF by default.

Use `ace_lab_alpha_dossier` for each finalist's tests, yearly stats and PnL diagnostics, then `ace_lab_local_pnl_corr` for date-aligned comparisons. Flag missing dates in legacy caches. This SQLite-first workflow costs 0 BRAIN calls.

ACE Lab Quant DB (quant.db) is the single source of truth. Never script raw `.db` queries or dump raw BRAIN JSON or PnL caches into `work/`. Use concise Markdown tables, JSON or `ace_lab_propose_note`. Only generate `.xlsx`, invoke spreadsheet plugins or run LibreOffice/workbook-render QA if the user explicitly requests an Excel file.

- In **Portfolio & Ops → Alpha Rankings**, only a human can trigger **Sync Unsubmitted** to import passing alphas or **Check Corr & PnL** to refresh correlations and ISO-dated PnL in SQLite. Neither action submits alphas.

## Submission co-pilot

For REGULAR, POWER_POOL or ATOM, read `ace_lab_hub_overview` and check each proposal receipt before continuing. Bot Auto-Submit OFF (default, ZERO_AUTO_SUBMIT): stage, prepare review and wait for human approval. When ON, complete ace_lab_hub_propose_stage → ace_lab_hub_propose_review → ace_lab_hub_propose_dispatch with sealed hashes, fresh official PASS checks only and within daily_submit_cap. Never submit or confirm directly.
