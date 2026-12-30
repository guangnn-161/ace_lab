# Rescue Diagnosis Rules

Use these failure modes to choose constraints for `rescue_tuner` or `tpe_tune` in `ace_lab_master_feed`. The `sim_trial_ledger` allows a repeat of the same AST by default only under different effective settings.

| Failure Mode | Symptom | Surgical First Fix (Change 1 Axis) |
|---|---|---|
| `HIGH_TURNOVER` | Turnover >= 70% (or hurting Fitness via cost drag) | Raise `decay` (e.g. 4 -> 10 -> 20), wrap signal in `ts_decay_linear(..., 10)`, or apply `hump(x, hump=0.01)` / `trade_when`. |
| `LOW_FITNESS` | Decent Sharpe, weak returns or excessive turnover | Smooth turnover first; test `group_neutralize(x, subindustry)` or cross-sectional `rank` vs raw scale. |
| `SUB_UNIVERSE_FAIL` | Passes full universe, fails liquid sub-universe | Test `winsorize(..., std=4)`, check `neutralization` (`INDUSTRY`/`SECTOR`), or move to a cleaner liquid universe. |
| `CONCENTRATED_WEIGHT` | Single-stock weight warning / fail | Lower `truncation` (`0.08 -> 0.04`), wrap outer signal with `rank` or `zscore`, or inspect sparse data gaps. |
| `INVERSION_CANDIDATE` | Strong negative Sharpe & Fitness meeting negated hurdles | Test `-1 * (<expr>)` ONCE and confirm the inverted economic hypothesis makes sense. |
| `CORR_CONFLICT` | Self or Prod correlation >= 0.70 (or PP >= 0.50) | Swap dataset family, add orthogonal conditioning (`trade_when`), or combine with unrelated `IMPORTED_SIGNAL` term in `memetic`. |
| `DEAD_CORE` | Repeated fails across decay/neutralization sweeps | Quarantine/drop the core and record the negative lesson instead of overfitting lookback windows. |

`evidence_check` isolates ordinary errors per alpha and endpoint (self corr, production corr, submission checks, and optional PnL). Use the returned evidence and error list to distinguish a failed check from missing data. Session expiry or cancellation can still interrupt the job.
