# Simulation Diagnosis & Rescue Playbook

Use this playbook when triaging weak or failing simulations. Hold the baseline constant and change **one axis per trial** using [simulation settings matrix](references/simulation-settings-matrix.md) and [rescue diagnosis rules](references/rescue-diagnosis-rules.md).

1. Pull recent outcomes with `ace_lab_studio_results({"region":"...","limit":40})` and controller failures via `ace_lab_studio_triage`. Inside a Master Regular run, inspect `ace_lab_master_evaluations` and `ace_lab_master_lineage`.
2. Classify each failure strictly: `HIGH_TURNOVER`, `SUB_UNIVERSE_FAIL`, `CONCENTRATED_WEIGHT`, `LOW_FITNESS`, `INVERSION_CANDIDATE`, `CORR_CONFLICT`, or `SYNTAX_DATA_GAP`.
3. Apply one surgical fix aligned to the failure mode and validate offline with `ace_lab_studio_validate_expr`. For strong negative Sharpe/Fitness signals, test sign inversion (`-1 * (<expr>)`) once instead of tuning windows blindly.
4. For multi-step repairs inside Master Regular, propose switching engine to `rescue_tuner` (`ace_lab_master_propose_switch_strategy` with `{"steps": 1..3}`) or `closed_loop` for controlled settings sensitivity & ablation.
5. Promote strong ordinary sims into reusable `IMPORTED_SIGNAL` terms via `ace_lab_master_import_history` (`dry_run: true` first) so `memetic` and `evolution` can combine orthogonal signals without re-simulating.
6. Keep a record of rejected settings and never claim an out-of-sample improvement from in-sample tuning alone.
