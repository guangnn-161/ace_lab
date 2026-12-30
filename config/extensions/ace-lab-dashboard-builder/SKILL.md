---
name: ace-lab-dashboard-builder
description: Pair recurring Lab watches with dashboard blocks covering Regular, SuperAlpha, catalog coverage, and freshness alerts.
category: workbench
version: "2.0.0"
tags: [dashboard, watch, cards, observability]
recommended_personas: [app-developer, analyst]
references: [references/watch-contract-and-blocks.md]
---
Load `ace_lab_playbook({"name":"ace-lab-dashboard-builder"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Inspect `ace_lab_lab_overview` and `ace_lab_get_project({})` first; propose recurring watches and dashboard blocks through `ace_lab_propose_watch` and `ace_lab_dashboard_draft` for human approval.
