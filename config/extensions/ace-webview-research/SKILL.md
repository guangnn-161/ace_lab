---
name: ace-webview-research
description: Browse WorldQuant BRAIN competitions, docs, underutilized data, and alpha details safely through ACE Lab's embedded WebView tools.
category: research
version: "1.0.0"
tags: [webview, brain, browsing, docs, competitions]
recommended_personas: [analyst, quant-developer, scribe]
references: [references/webview-safety.md]
---
Load `ace_lab_playbook({"name":"ace-webview-research"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Always use `ace_lab_webview_list`, `ace_lab_webview_inspect`, `ace_lab_webview_screenshot`, `ace_lab_webview_open`, and `ace_lab_webview_act` for embedded WebView Lab tabs. Never call Chrome DevTools for these tabs.
