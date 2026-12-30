---
name: ace-gate-reviewer
description: Audit the four Lab research gates and distinguish failed numeric checks from missing observations across Regular and SuperAlpha runs.
category: governance
version: "2.0.0"
tags: [gates, leakage, overfit, causality]
recommended_personas: [critic, analyst]
references: [references/gate-thresholds.md]
---
Load `ace_lab_playbook({"name":"ace-gate-reviewer"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Cross-check `ace_lab_lab_overview`, `ace_lab_master_evidence`, and `ace_lab_super_evidence` before auditing the four fixed gates with `ace_lab_run_gate`.
