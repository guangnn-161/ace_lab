# Coordinate a bounded review

Use when a task cleanly splits into independent read/draft owners (e.g., Data Discovery vs FastExpr Audit vs SuperAlpha Source Check). Require an explicit split grant, worker cap, allowed adapters, shared scope, and acceptance criteria. Stay solo without a grant or under read-only access.

1. Call `ace_lab_lab_overview`, `ace_lab_get_project({})`, and `ace_lab_list_notes({"limit":10})` to freeze one shared `(region, delay, universe, track)` scope and active `run_id` across all workers.
2. Pick [a split pattern](references/split-patterns.md) and call `ace_lab_split` with strictly disjoint briefs (`mode: "parallel"` or `"sequential"`, respecting `max_workers`).
3. Record `split_run_id`, child IDs, and states. Any failed worker or mismatched denominator/scope blocks merging. Never expand worker count or access silently.
4. Synthesize one compact ledger containing verified metrics, Master run revisions, pending approval IDs, unresolved discrepancies, and independent critic notes for the human researcher.

## SQLite-first review

For passed-alpha triage, have workers call `ace_lab_alpha_leaderboard` first, inspect individual tests, yearly stats and diagnostics with `ace_lab_alpha_dossier`, then compare date-aligned cached PnL with `ace_lab_local_pnl_corr` (0 BRAIN calls). Report legacy caches missing dates. ZERO auto-submit.

ACE Lab Quant DB (quant.db) is the single source of truth. Never script raw `.db` queries or dump raw BRAIN JSON or PnL caches into `work/`. Merge results as concise Markdown tables, JSON or `ace_lab_propose_note`. Only generate `.xlsx`, invoke spreadsheet plugins or run LibreOffice/workbook-render QA if the user explicitly requests an Excel file.
