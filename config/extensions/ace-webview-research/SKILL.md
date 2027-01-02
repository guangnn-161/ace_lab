---
name: ace-webview-research
description: Read BRAIN Community, official notices and docs, or unavailable Themes and competitions. Leave sign-in to humans.
category: research
version: "1.0.0"
tags: [webview, brain, browsing, docs, competitions]
recommended_personas: [analyst, quant-developer, scribe]
references: [references/webview-safety.md]
---
Load `ace_lab_playbook({"name":"ace-webview-research"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead.

Use only `ace_lab_webview_list`, `ace_lab_webview_inspect`, `ace_lab_webview_screenshot`, `ace_lab_webview_open`, and `ace_lab_webview_act`. Never call Chrome DevTools or submit via WebView.
