---
name: wqb-evolution-campaigns
description: Run native evolutionary search, tune campaign constraints, and manage simulation budgets.
category: search
version: "2.0.0"
tags: [campaigns, evolution, memetic, forge, budget, controller]
recommended_personas: [quant-developer, analyst]
references: [references/campaign-and-controller-guide.md]
---
Load `ace_lab_playbook({"name":"wqb-evolution-campaigns"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Drive native, zero-LLM Master Regular search with `ace_lab_master_feed(..., spec={...})` or optional `policy.auto_feed_spec`. Use >=100 candidates per scope in multiples of 10 to saturate multi-sim. The engine allocates formulas, mates diverse elites, and tunes settings from recorded evidence. For SuperAlpha campaigns use `ace_lab_super_strategies` and `ace_lab_super_runs`.
