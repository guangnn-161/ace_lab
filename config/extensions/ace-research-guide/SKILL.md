---
name: ace-research-guide
description: Frame testable quant hypotheses, reserve holdouts, and route into Master Regular, Master SuperAlphas, or WebView Lab cleanly.
category: research
version: "2.0.0"
tags: [hypothesis, evidence, holdout, master-regular, superalpha]
recommended_personas: [analyst, scribe]
references: [references/hypothesis-template.md]
---
Load `ace_lab_playbook({"name":"ace-research-guide"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Start with `ace_lab_lab_overview` for project, session, and fleet status. Use `ace_lab_master_*` for Regular/Power Pool/Atom runs, `ace_lab_super_*` for SuperAlphas, `ace_lab_studio_*` for catalog/drafts, and `ace_lab_webview_*` for embedded WebView tabs. ZERO auto-submit. Only a human may submit an alpha.
