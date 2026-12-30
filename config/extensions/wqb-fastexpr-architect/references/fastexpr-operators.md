# FastExpr Operators Reference

Use only operators verified in the target account scope. Combine sparingly for out-of-sample robustness.

| Family | Key Operators | Notes |
|---|---|---|
| Cross-sectional | `rank`, `zscore`, `scale`, `winsorize`, `quantile`, `normalize` | Control outlier impact and concentration; `rank` bounds `[0, 1]`. |
| Time-series | `ts_delta`, `ts_delay`, `ts_mean`, `ts_std_dev`, `ts_rank`, `ts_zscore`, `ts_decay_linear`, `ts_corr`, `ts_regression`, `ts_ir`, `ts_arg_max` | Match lookback windows to data cadence (5/10/20d price, 60/120/250d fundamentals). |
| Missing-data fill | `ts_backfill`, `group_backfill` | Free under Power Pool `net_ops` counting (count once as free, never double-subtract). |
| Group neutralization | `group_rank`, `group_zscore`, `group_neutralize`, `group_mean`, `group_scale` | Pair with `sector`, `industry`, `subindustry`, `market`, or `country` (GLB/ASI/EUR). |
| Vector reduction | `vec_avg`, `vec_sum`, `vec_stddev`, `vec_max`, `vec_min`, `vec_count` | Required to collapse `VECTOR` fields into `MATRIX` before `ts_*` or `rank`. |
| Turnover control | `trade_when`, `hump`, `hump_decay`, `ts_decay_linear`, `ts_target_tvr_decay` | Smooth noisy signals without erasing economic meaning. |
| Power Pool rule | `net_ops <= 8`, `<= 3` non-grouping datafields | Grouping keys do not count toward the 3-field limit. |
