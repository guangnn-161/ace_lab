# Gate thresholds and evidence ledger

Source: ACE Lab `governance/gates.py`, reviewed 2026-12-29. These checks govern Lab evidence only. Example item R7 cites BRAIN settings S4 dated 2025-01-02 for USA TOP3000 Delay 1.

| Gate and run | Required checks | Example finding |
|---|---|---|
| data_integrity G11 | row_count ≥ 100, 0 ≤ missing_ratio ≤ 0.05, ISO date_start < date_end, has_source true | 120 rows, 0.05, 2024-01-02 to 2024-06-28, true. Pass at boundary. |
| hypothesis_register G12 | Item title ≥ 5 characters, body ≥ 20, trimmed falsification_rule ≥ 10, horizon and benchmark present | Lengths 12, 64 and 8 with both fields present. Fail on rule length. |
| causality_check G13 | cutoff_invariant_count ≥ 3, future_leak_detected false, execution_lag_bars ≥ 1 | 3, false, 1. Pass. Reproduce the three cutoff comparisons. |
| overfit_check G14 | sharpe_oos, wfe and deflated_sharpe each ≥ 0.5, trials_count ≥ 1 | 0.7, missing, 0.6, 12. Gate fails for missing evidence. Do not impute zero. |

For an unrun gate record “pending” without inventing a run ID. Preserve G12 and G14 when requesting a revised registration and a rerun.
