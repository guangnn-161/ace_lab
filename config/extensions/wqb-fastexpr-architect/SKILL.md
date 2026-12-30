---
name: wqb-fastexpr-architect
description: Design typed FastExpr alphas honoring Power Pool net_ops, ATOM locks, and vector rules; validate offline and stage cleanly.
category: alpha-design
version: "2.0.0"
tags: [FastExpr, operators, power-pool, vectors, repair]
recommended_personas: [quant-developer, analyst]
references: [references/fastexpr-operators.md, references/vector-and-repair-rules.md]
---
Load `ace_lab_playbook({"name":"wqb-fastexpr-architect"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Validate every candidate offline with `ace_lab_studio_validate_expr`. Stage drafts into Alpha Lab with `ace_lab_studio_stage_expressions` or directly into a Master Regular run with `ace_lab_master_stage_candidates`.
