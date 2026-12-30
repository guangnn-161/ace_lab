# Campaign & Controller Engine Guide

## Master Regular — 7 Swappable Engines

| Engine | Best Use Case | Typical Next Engine |
|---|---|---|
| `staged_batch` | Screen fresh drafted hypotheses & invert strong negatives | `rescue_tuner` or `memetic` |
| `forge` | Broad dataset/field sweep over screened catalog snapshots | `staged_batch` or `memetic` |
| `memetic` | Combine verified `IMPORTED_SIGNAL` terms without re-simulating Gen1 | `closed_loop` or `transfer` |
| `evolution` | Population TPE + MAP-Elites + path relinking over training terms | `rescue_tuner` or `closed_loop` |
| `closed_loop` | Controlled baseline / sensitivity / ablation evidence generation | `transfer` or human review |
| `rescue_tuner` | Targeted 1-to-3 step repairs for turnover/fitness/sub-universe fails | `closed_loop` or `memetic` |
| `transfer` | Cross-region / cross-universe verification (`>= 2` scope IDs) | Human evidence pack |

## Master SuperAlphas — 5 Swappable Engines

| Engine | Best Use Case | Spend Profile |
|---|---|---|
| `selection_sweep` | Expand & screen selection templates (`>= 10` components) | `preview_cap` + baseline pairs |
| `combo_evolution` | Mutate/recombine `s = generate_stats(alpha)` combo weights | Single-sim (`<= 3` conc) |
| `adaptive_tpe_map` | TPE + 8×8 MAP-Elites (`Selection /8` × `Combo ops /10`) | Single-sim (`<= 3` conc) |
| `staged_grid` | Deterministic Cartesian grid & `-1 * (<combo>)` inversions | Single-sim (`<= 3` conc) |
| `source_sensitivity` | Local constituent concentration & effective-groups diffs | **0 BRAIN spend** |

Guardrails: cumulative spend never resets across switches; pause/reconcile cleanly before modifying scope; avoid overfitting by preserving holdout/validation separation.
