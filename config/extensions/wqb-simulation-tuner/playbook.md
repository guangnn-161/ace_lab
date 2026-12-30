# Simulation Diagnosis & Rescue Playbook

Use this playbook when triaging weak or failing simulations. Hold the baseline constant and change **one axis per trial** using [simulation settings matrix](references/simulation-settings-matrix.md) and [rescue diagnosis rules](references/rescue-diagnosis-rules.md).

1. Pull recent outcomes with `ace_lab_studio_results({"region":"...","limit":40})` and controller failures via `ace_lab_studio_triage`. Inside a Master Regular run, inspect `ace_lab_master_evaluations` and `ace_lab_master_lineage`.
2. Classify each failure strictly: `HIGH_TURNOVER`, `SUB_UNIVERSE_FAIL`, `CONCENTRATED_WEIGHT`, `LOW_FITNESS`, `INVERSION_CANDIDATE`, `CORR_CONFLICT`, or `SYNTAX_DATA_GAP`.
3. Preview and stage typed repairs using `ace_lab_master_feed(..., spec={...})` with `rescue_tuner`, or use `tpe_tune` for settings-only trials. TPE favors the `INDUSTRY/8/0.08` and `STATISTICAL/6/0.08` priors when ranking neutralization/decay/truncation.
4. Use default multi-sim packing (`sim_batch_size=10`, `sim_concurrency=10`). `quick_simulate` accepts up to 200 expressions, and `batch_simulate` coalesces inputs with matching effective settings. Use `batch_size` / `concurrency` for explicit user overrides. The `sim_trial_ledger` skips duplicate AST/settings trials by default.
5. Review per-alpha `evidence_check` results and their error details before promoting winners. A failed evidence endpoint can leave partial results while other alphas are still checked. Import passing sims via `ace_lab_master_import_history` with `dry_run: true` first.
6. Record the rejected settings and verify apparent improvements on holdout data.
