---
name: wqb-master-regular
description: Run unified Regular, Power Pool, and Atom research via Master Regular with sealed quotes, 7 swappable engines, and ZERO auto-submit.
version: "2.0.0"
category: search
tags: [master-regular, power-pool, atom, quotes, engines]
recommended_personas:
  - analyst
  - quant-developer
references:
  - references/run-safety.md
  - references/payload-recipes.md
---

# WQB Master Regular

Coordinate Regular, Power Pool, and Atom research using the 23 `ace_lab_master_*` tools.
- Start with `ace_lab_lab_overview` and `ace_lab_master_runs` to load state, revision, and balances.
- Reuse historical `sim_results`, `trials`, and `mp_evaluation` via dry-run preview before importing.
- Switch between `staged_batch`, `evolution`, `memetic`, `forge`, `closed_loop`, `rescue_tuner`, and `transfer` via reviewed proposals only.
- Load [payload recipes](references/payload-recipes.md) before drafting JSON payloads and [run safety](references/run-safety.md) before quoting or recovering errors.
- ZERO auto-submit: never submit or confirm review. Only a human submits outside ACE Lab.
