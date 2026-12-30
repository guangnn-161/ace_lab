---
name: wqb-fastexpr-architect
description: Tune typed FastExpr generation constraints and diagnose vector, grouping, Power Pool, and ATOM rules.
category: alpha-design
version: "2.0.0"
tags: [FastExpr, operators, power-pool, vectors, repair]
recommended_personas: [quant-developer, analyst]
references: [references/fastexpr-operators.md, references/vector-and-repair-rules.md]
---
Load `ace_lab_playbook({"name":"wqb-fastexpr-architect"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Tune `spec` in `ace_lab_master_feed(..., spec={...})` for Master Regular. The engine uses `typed_ast.py` to build and stage type-safe candidates automatically. Use `ace_lab_studio_validate_expr` to diagnose an existing expression offline.
