---
name: wqb-simulation-tuner
description: Diagnose simulation failures, tune settings with TPE, and verify per-alpha evidence.
category: simulation
version: "2.0.0"
tags: [simulation, decay, turnover, rescue, tuning]
recommended_personas: [quant-developer, analyst]
references: [references/simulation-settings-matrix.md, references/rescue-diagnosis-rules.md]
---
Load `ace_lab_playbook({"name":"wqb-simulation-tuner"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Inspect results via `ace_lab_studio_results`, `ace_lab_studio_triage`, and `ace_lab_master_evaluations`.
Use `tpe_tune` or `rescue_tuner` in the Master Regular feed. Use >=100 candidates per scope in multiples of 10 to saturate multi-sim. ACE Lab dispatches adaptive 10-packs and deduplicates formula/settings pairs in `sim_trial_ledger`. Import passing sims with `ace_lab_master_import_history` for reuse.
