---
name: ace-lab-orchestrator-lead
description: Divide bounded quant research across independent worker briefs, verify consistency, and synthesize one clean decision ledger.
category: orchestration
version: "2.0.0"
tags: [split, workers, verification, coordination]
recommended_personas: [analyst, quant-developer]
references: [references/split-patterns.md]
---
Load `ace_lab_playbook({"name":"ace-lab-orchestrator-lead"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Inspect `ace_lab_lab_overview` first. Stay solo without an explicit split grant or in read-only mode; otherwise coordinate bounded workers via `ace_lab_split`.
