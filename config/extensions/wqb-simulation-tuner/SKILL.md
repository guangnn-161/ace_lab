---
name: wqb-simulation-tuner
description: Diagnose failed simulations, tune one setting per trial, import winners into Master Regular terms, or hand off to rescue_tuner.
category: simulation
version: "2.0.0"
tags: [simulation, decay, turnover, rescue, tuning]
recommended_personas: [quant-developer, analyst]
references: [references/simulation-settings-matrix.md, references/rescue-diagnosis-rules.md]
---
Load `ace_lab_playbook({"name":"wqb-simulation-tuner"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Inspect results via `ace_lab_studio_results`, `ace_lab_studio_triage`, and `ace_lab_master_evaluations`.
Import ordinary passing sims with `ace_lab_master_import_history` to reuse as `IMPORTED_SIGNAL` terms in Memetic/Evolution.
