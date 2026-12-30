---
name: wqb-master-super
description: Run unified SuperAlpha selection, combo, MAP-Elites, and 0-spend source-sensitivity workflows via Master SuperAlphas with ZERO auto-submit.
version: "1.0.0"
category: search
tags: [superalpha, selection, combo, map-elites, zero-auto-submit]
recommended_personas:
  - analyst
  - quant-developer
references:
  - references/super-syntax-and-safety.md
  - references/super-payload-recipes.md
---

# WQB Master SuperAlphas

Coordinate SuperAlpha runs using the 25 `ace_lab_super_*` tools (single-sim only, concurrency <= 3, >= 10 components).
- Start with `ace_lab_lab_overview`, `ace_lab_super_vocab`, and `ace_lab_super_runs`.
- Validate selections & combos offline before staging; use `source_sensitivity` manifests for 0-BRAIN-spend concentration checks.
- Rotate `selection_sweep`, `combo_evolution`, `adaptive_tpe_map`, `staged_grid`, and `source_sensitivity` via reviewed proposals only.
- Read [syntax and safety](references/super-syntax-and-safety.md) and [payload recipes](references/super-payload-recipes.md) before drafting.
- ZERO auto-submit: never submit a SuperAlpha. Only a human submits outside ACE Lab.
