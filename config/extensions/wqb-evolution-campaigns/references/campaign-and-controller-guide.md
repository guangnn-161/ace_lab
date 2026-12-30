# Campaign & Controller Engine Guide

## Master Regular Native Formula Search

The zero-LLM engine consumes typed catalog fields and recorded simulation evidence. Select a family in `ace_lab_master_feed(..., spec={...})`, or pass the same constraint object as `draft.policy.auto_feed_spec` for refills bounded by `send_cap`.

| Component | Decision |
|---|---|
| `ThompsonBandit` | Allocates the `auto` mix across strategy arms using simulation outcomes, an exploration floor, and a per-arm cap. |
| `MapElitesArchive` | Keeps a 6×5 grid per region and dataset (turnover band × operator-family bucket). `pole_pairs()` pairs high-Sharpe elites with low-correlation counterparts. |
| `ASTPathRelinker` | Swaps compatible typed subtrees between parents. It can strip `ts_backfill` or bridge it with a transform such as `ts_zscore` or `ts_delta`. |
| `VNS` | Explores windows, transforms, vector reducers, and same-unit field swaps. It can smooth high-turnover candidates or invert strongly negative ones. |
| `TPEConfigurator` | Ranks unseen settings tuples using outcomes and priors for neutralization/decay/truncation of `INDUSTRY/8/0.08` and `STATISTICAL/6/0.08`. Restrict options through `spec.settings_space` where needed. |
| `rescue_tuner` | Prioritizes promising near-misses and strong negative candidates from local evidence for typed repairs and settings variants. |

`evolution` interleaves the four focused strategies `path_relink`, `vns`, `tpe_tune`, and `rescue_tuner`. Use staged and historical evidence without repeating an already-tried AST/settings pair. Run-controller choices and cross-scope verification are covered by `wqb-master-regular`.

## Master SuperAlphas — 5 Swappable Engines

| Engine | Best Use Case | Spend Profile |
|---|---|---|
| `selection_sweep` | Expand & screen selection templates (`>= 10` components) | `preview_cap` + baseline pairs |
| `combo_evolution` | Mutate/recombine `s = generate_stats(alpha)` combo weights | Single-sim (`<= 3` conc) |
| `adaptive_tpe_map` | TPE + 8×8 MAP-Elites (`Selection /8` × `Combo ops /10`) | Single-sim (`<= 3` conc) |
| `staged_grid` | Deterministic Cartesian grid & `-1 * (<combo>)` inversions | Single-sim (`<= 3` conc) |
| `source_sensitivity` | Local constituent concentration & effective-groups diffs | **0 BRAIN spend** |

Guardrails: cumulative spend never resets across switches; pause/reconcile cleanly before modifying scope; avoid overfitting by preserving holdout/validation separation.
