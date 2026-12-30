# FastExpr Architect Playbook

Use this playbook to turn verified field hypotheses into valid, economical FastExpr expressions ready for `REGULAR`, `POWER_POOL`, or `ATOM` evaluation.

1. Confirm field types (`MATRIX`, `VECTOR`, `GROUP`), dataset membership, and scope from `wqb-data-discovery` (`ace_lab_studio_fields` or `ace_lab_master_feed`).
2. Compose expressions using [FastExpr operators](references/fastexpr-operators.md) and enforce [vector, Power Pool, and repair rules](references/vector-and-repair-rules.md):
   - **`POWER_POOL`**: `net_ops <= 8` (`ts_backfill` and `group_backfill` are free — never double-subtract), `<= 3` distinct non-grouping datafields (grouping fields excluded from field cap).
   - **`ATOM`**: strictly one dataset across all non-grouping datafields.
3. Validate **every** expression offline with `ace_lab_studio_validate_expr({"expression":"...","region":"...","delay":1,"universe":"..."})`. Zero syntax errors, zero un-reduced `VECTOR` fields, zero lookahead.
4. For exploratory drafts, append to Alpha Lab via `ace_lab_studio_stage_expressions({"expressions":[{"expression":"...","hypothesis":"..."}],"replace":false})`.
5. For orchestrated runs, stage directly into Master Regular via `ace_lab_master_stage_candidates` using the run's current `expected_revision` and unique `request_id`, then inspect `ace_lab_master_preflight` to verify cache hits vs fresh work.
6. If any expression fails validation, repair one issue at a time and re-validate before staging. Never submit alphas automatically.
