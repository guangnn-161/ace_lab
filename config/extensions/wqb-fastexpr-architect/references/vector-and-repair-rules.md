# Vector, Complexity, and Repair Rules

1. **Vector type error**: Always reduce `VECTOR` fields immediately: `vec_avg(f)` for central tendency, `vec_stddev(f)` for dispersion, `vec_sum(f)` for totals. Never pass raw `VECTOR` into `ts_mean`, `rank`, or `+`/`-`/`/`.
2. **Sparse / event fields**: Wrap slow fundamental, insider, or analyst fields with `ts_backfill(x, 60)` or `group_backfill(x, subindustry, 60)` before computing deltas or cross-sectional ranks.
3. **Power Pool counting (`net_ops`)**: Count every operator call EXCEPT `ts_backfill` and `group_backfill`. Keep total `net_ops <= 8`. Never double-subtract backfill calls when tallying. Keep distinct non-grouping datafields `<= 3`.
4. **ATOM single-dataset lock**: Confirm every non-grouping datafield shares the same `dataset_id` via `ace_lab_studio_fields` or `ace_lab_master_feed`.
5. **Division safety**: Guard denominators with `add(abs(den), 1e-6)` or `ts_std_dev(x, 20)` over a wide enough window, or apply `winsorize(num / den, std=4)`.
6. **Syntax & parens**: Always re-run `ace_lab_studio_validate_expr` after any edit. Reject expressions containing forbidden submission keys or URLs.
7. **Repair discipline**: Fix one structural fault at a time and keep the economic hypothesis intact. If the core itself proves dead after multiple clean variations, drop it instead of overfitting windows.
