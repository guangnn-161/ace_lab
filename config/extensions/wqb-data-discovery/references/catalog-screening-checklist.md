# Catalog Screening Checklist

Always verify fields against the exact `instrument`, `region`, `delay`, and `universe` before drafting expressions.

| Check | Rule / Heuristic | Action if Failed |
|---|---|---|
| Snapshot presence | Local snapshot exists for target `(region, delay, universe)` | Quote `CATALOG` and call `ace_lab_master_propose_catalog_refresh`. |
| Field type | Match `MATRIX` (numeric cross-section), `VECTOR` (wrap with `vec_avg`/`vec_sum`/`vec_stddev`), `GROUP` (grouping keys only) | Wrap vectors before `ts_*`/`rank` operators; exclude `GROUP` fields from arithmetic. |
| Coverage & sparsity | Prefer coverage >= 0.70 for broad universes (`TOP3000`/`EUR`/`ASI`/`GLB`), or wrap sparse fields with `ts_backfill(x, 60)` / `group_backfill` | Check backfill stability; reject near-empty fields. |
| Novelty & crowding | Favor `Platform Virgin` and `Locally Untested` over heavily crowded `pv1` fields; track `userCount` / `alphaCount` | Never label `UNKNOWN` as `Platform Virgin` without platform verification. |
| Blacklist & dead cores | Skip fields marked blacklisted in Quality Guards or tied to dead cores | Document skipped fields and pick orthogonal datasets. |
| ATOM lock | All non-grouping datafields must belong to **one** `dataset_id` (`same_dataset_only`) | Drop cross-dataset fields or switch track to `REGULAR`. |
| Region notes | Delay 0 requires tighter lookahead hygiene; KOR/TWN/ASI/EUR need regional liquidity/neutralization checks | Record region-specific caveats and never assume USA TOP3000 defaults transfer directly. |
