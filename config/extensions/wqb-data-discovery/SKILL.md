---
name: wqb-data-discovery
description: Discover catalog fields by coverage, novelty, type, and ATOM dataset compatibility.
category: data
version: "2.0.0"
tags: [catalog, coverage, freshness, fields, virgin]
recommended_personas: [analyst, quant-developer]
references: [references/catalog-screening-checklist.md]
---
Load `ace_lab_playbook({"name":"wqb-data-discovery"})` on demand. Read references with `ace_lab_skill`. Respect the thread's access ceiling.

Start with `ace_lab_lab_overview` and `ace_lab_studio_context`. For Master Regular discovery, send `dataset_ids=[]` and `field_ids=[]` to `ace_lab_master_feed` with coverage and novelty constraints.
Never guess missing field names — propose `ace_lab_master_propose_catalog_refresh` when snapshots are absent.
