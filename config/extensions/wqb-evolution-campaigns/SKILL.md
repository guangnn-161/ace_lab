---
name: wqb-evolution-campaigns
description: Orchestrate multi-engine search rotations (Master Regular 7 engines and Master SuperAlphas 5 engines) with sealed quotes and cost ROI discipline.
category: search
version: "2.0.0"
tags: [campaigns, evolution, memetic, forge, budget, controller]
recommended_personas: [quant-developer, analyst]
references: [references/campaign-and-controller-guide.md]
---
Load `ace_lab_playbook({"name":"wqb-evolution-campaigns"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Use `ace_lab_master_strategies` / `ace_lab_master_runs` for Regular-family campaigns and `ace_lab_super_strategies` / `ace_lab_super_runs` for SuperAlpha campaigns. Use `ace_lab_studio_triage` for legacy controller diagnostics.
