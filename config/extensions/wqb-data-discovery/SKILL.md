---
name: wqb-data-discovery
description: Screen BRAIN datasets and fields for coverage, novelty, field types, and ATOM compatibility using Studio and Master Regular tools.
category: data
version: "2.0.0"
tags: [catalog, coverage, freshness, fields, virgin]
recommended_personas: [analyst, quant-developer]
references: [references/catalog-screening-checklist.md]
---
Load `ace_lab_playbook({"name":"wqb-data-discovery"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Start with `ace_lab_lab_overview` and `ace_lab_studio_context`, then screen local snapshots via `ace_lab_studio_datasets`, `ace_lab_studio_fields`, and `ace_lab_master_feed`.
Never guess missing field names — propose `ace_lab_master_propose_catalog_refresh` when snapshots are absent.
