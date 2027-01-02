# Data Discovery & Catalog Screening Playbook

Use this playbook before designing FastExpr alphas. Apply [the catalog screening checklist](references/catalog-screening-checklist.md) to avoid stale, blacklisted, or mismatched fields.

1. Read `ace_lab_lab_overview` and `ace_lab_studio_context` to lock `region`, `delay`, `universe`, `neutralization`, and `research_track` (`REGULAR`, `POWER_POOL`, or `ATOM`).
2. Preview `ace_lab_master_feed` with `dataset_ids: []`, `field_ids: []`, and `spec: {underutilized_only: true, min_coverage: 0.60, field_novelty: "any"}` to discover eligible fields from local snapshots. Pin IDs only when the study requires them.
3. Use `platform_virgin` or `locally_untested` for stricter novelty. Unknown platform novelty is distinct from verified virgin status. Use `single_dataset: true` for ATOM. Inspect specific fields via `ace_lab_studio_datasets` and `ace_lab_studio_fields` when needed.
4. If local snapshots are missing (`SNAPSHOT_MISSING`) or stale, do NOT fabricate field names. Create a `CATALOG` quote via `ace_lab_master_quote` and request human approval with `ace_lab_master_propose_catalog_refresh`.
5. Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead.
6. Return a dated shortlist containing `dataset_id`, `field_id`, `field_type` (`MATRIX`/`VECTOR`/`GROUP`), `coverage`, `novelty`, and any unresolved missing snapshot gaps.
