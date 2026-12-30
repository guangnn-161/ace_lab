# Vector, Complexity, and Repair Rules

1. **Type conversion**. `typed_ast.py` reduces `VECTOR` fields via `vec_*` before matrix transforms. Pass `MATRIX` fields through directly. `densify` accepts only a `GROUP` field.
2. **Size-group keys**. The AST builds `bucket(rank(ts_backfill(size, d)), range='0,1,0.2')` for numeric size fields after any required vector reduction.
3. **Sparse fields**. Use a single backfill when the strategy and cadence warrant it. The AST forbids `ts_backfill(ts_backfill(...))`. The five-op `ortho_inner_rank` base uses no backfill.
4. **Power Pool counting (`net_ops`)**. Backfill ops are free. Keep `net_ops <= 8` and distinct non-grouping fields `<= 3`. The feed's `max_ops` constraint is separate. `composite` requires at least nine ops.
5. **ATOM single-dataset lock**. Use `single_dataset: true` and confirm that all non-grouping fields come from the same catalog dataset.
6. **Repair discipline**. Tune one `spec` constraint at a time and preview again. For existing expressions outside the feed, validate each repair with `ace_lab_studio_validate_expr`. Drop repeatedly failing cores.
