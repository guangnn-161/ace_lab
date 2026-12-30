# FastExpr Architect Playbook

Use this playbook to constrain typed formula generation for `REGULAR`, `POWER_POOL`, or `ATOM` evaluation.

1. Confirm the hypothesis and scope with `wqb-data-discovery`. Use the catalog to resolve `MATRIX`, `VECTOR`, `GROUP`, and dataset membership.
2. Set `strategy`, `max_ops`, and any window or operator constraints in `ace_lab_master_feed(..., spec={...})`. Let `typed_ast.py` construct and validate the AST. Use [FastExpr operators](references/fastexpr-operators.md) and [vector, Power Pool, and repair rules](references/vector-and-repair-rules.md) to diagnose preview results.
3. Start with `max_ops: 6`. The `ortho_inner_rank` family has a five-op base and uses no `ts_backfill`. `composite` requires `max_ops >= 9`. Apply the track's limits too. Power Pool allows at most eight net ops and three non-grouping fields. ATOM locks all non-grouping fields to one dataset.
4. Adjust `spec` if the preview is sparse or invalid. Stage with `preview: false` and the current revision, then preflight. Keep Master Regular generation inside the feed so type checks and dedup apply.
5. Diagnose existing expressions with `ace_lab_studio_validate_expr` and preserve the economic hypothesis through each repair. Never submit alphas automatically.
