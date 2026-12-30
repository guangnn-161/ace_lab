# Simulation Settings Matrix

Change one axis at a time against a frozen baseline to isolate real signal improvement from curve-fitting.

The native `tpe_tune` priors are `INDUSTRY/8/0.08` and `STATISTICAL/6/0.08` (neutralization/decay/truncation). Limit these axes with `spec.settings_space` for controlled comparisons. `sim_trial_ledger` deduplicates by canonical AST and normalized effective settings across Regular simulation paths.

| Setting | Baseline Guidance | Effect & Tradeoff |
|---|---|---|
| `delay` | `1` (standard), `0` (only when point-in-time verified) | Delay 0 raises turnover & lookahead sensitivity; higher hurdles apply. |
| `universe` | `TOP3000`/`TOP1000` (USA), liquid regional tier (EUR/ASI/KOR/TWN/GLB) | Smaller universes reduce capacity/sub-universe headroom; larger universes test breadth. |
| `neutralization` | `SUBINDUSTRY` or `INDUSTRY` (equity), `MARKET`/`SECTOR`/`COUNTRY` (GLB/ASI) | Tighter neutralization lowers factor/beta tilt and improves Sharpe stability, sometimes lifting turnover. |
| `decay` | `0`–`4` (slow fundamental), `4`–`15` (fast price/volume/news) | Raising decay lowers turnover and smooths PnL, but over-decaying lags fast alpha. |
| `truncation` | `0.08` (standard), `0.03`–`0.05` (concentrated weight rescue) | Caps single-stock weight; reduces idiosyncratic blow-ups. |
| `pasteurization` | `ON` (recommended) | Removes out-of-universe NaNs/values to keep backtest realistic. |
| `nan_handling` | `OFF` (explicitly backfill inside expression when needed) | Avoid silent zero-fill bias unless economically justified. |
| `max_trade` | `OFF` (check liquidity impact explicitly for high-turnover alphas) | Enabling caps daily trading size and tests execution realism. |

Dispatch defaults are `sim_batch_size=10` and `sim_concurrency=10`, with AIMD backoff and recovery. `quick_simulate` accepts 1–200 expressions with one settings object. `batch_simulate` auto-coalesces compatible settings into packs of up to 10. Explicit user overrides use `batch_size` (1–10) and `concurrency` (1–16).
