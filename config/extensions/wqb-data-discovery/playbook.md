# Data Discovery & Catalog Screening Playbook

Use this playbook before designing FastExpr alphas. Apply [the catalog screening checklist](references/catalog-screening-checklist.md) to avoid stale, blacklisted, or mismatched fields.

1. Read `ace_lab_lab_overview` and `ace_lab_studio_context` to lock `region`, `delay`, `universe`, `neutralization`, and `research_track` (`REGULAR`, `POWER_POOL`, or `ATOM`).
2. Browse datasets with `ace_lab_studio_datasets({"region":"...","delay":1,"universe":"...","category":"...","limit":40})` and inspect candidate fields with `ace_lab_studio_fields({"dataset_id":"...","region":"...","delay":1,"universe":"...","limit":80})`.
3. When inside a Master Regular run, call `ace_lab_master_feed` with `preview: true` to classify field novelty (`Platform Virgin` vs `UNKNOWN` vs `Locally Untested`), dead-core/blacklist status, and `same_dataset_only` compatibility for `ATOM`.
4. If local snapshots are missing (`SNAPSHOT_MISSING`) or stale, do NOT fabricate field names. Create a `CATALOG` quote via `ace_lab_master_quote` and request human approval with `ace_lab_master_propose_catalog_refresh`.
5. For competition or underutilized-field hints shown in WebView Lab, load `ace-webview-research` and inspect via `ace_lab_webview_inspect` — never call Chrome DevTools.
6. Return a dated shortlist containing `dataset_id`, `field_id`, `field_type` (`MATRIX`/`VECTOR`/`GROUP`), `coverage`, `novelty`, and any unresolved missing snapshot gaps.
