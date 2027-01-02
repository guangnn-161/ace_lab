---
name: ace-research-guide
description: Register testable quant hypotheses, set holdouts, and route research to the right ACE Lab workflow.
category: research
version: "2.0.0"
tags: [hypothesis, evidence, holdout, master-regular, superalpha]
recommended_personas: [analyst, scribe]
references: [references/hypothesis-template.md]
---
Load `ace_lab_playbook({"name":"ace-research-guide"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Start with `ace_lab_lab_overview`. Use `ace_lab_master_*`, `ace_lab_super_*` and `ace_lab_studio_*` for local research. Bot Auto-Submit is OFF by default.

Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead.

For unpinned Master Regular research, use `ace_lab_master_feed` with `dataset_ids=[]`, `field_ids=[]`, and catalog coverage and novelty constraints.
