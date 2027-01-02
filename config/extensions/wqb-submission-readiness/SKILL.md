---
name: wqb-submission-readiness
description: Audit dated alpha evidence and prepare batches for human submission review.
category: governance
version: "2.0.0"
tags: [readiness, correlation, eligibility, power-pool, human-review]
recommended_personas: [critic, analyst]
references: [references/submission-checklist.md]
---
Load `ace_lab_playbook({"name":"wqb-submission-readiness"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Audit `ace_lab_master_evidence` and `ace_lab_super_evidence` independently per track (`REGULAR`, `POWER_POOL`, `ATOM`, `SUPER`). ZERO auto-submit by default. Only a human can enable Bot Auto-Submit.
