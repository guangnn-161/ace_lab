---
name: wqb-master-regular
description: Run Regular, Power Pool, and ATOM research with typed formula constraints, packed simulations, and sealed quotes.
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

Coordinate Regular, Power Pool, and ATOM research through Master Regular.
- Start with `ace_lab_lab_overview` and `ace_lab_master_runs` to load state, revision, and balances.
- Reuse historical `sim_results`, `trials`, and `mp_evaluation` via dry-run preview before importing.
- Generate and stage via `ace_lab_master_feed(..., spec={...})` using constraints only. Size every batch to saturate multi-sim: >=100 candidates per scope (multiples of 10, up to 500 per feed) so all 10-pack concurrent slots stay full.
- The `sim_trial_ledger` filters duplicates per effective setting. Use a distinct setting for an intentional new trial.
- Load [payload recipes](references/payload-recipes.md) before drafting JSON payloads and [run safety](references/run-safety.md) before quoting or recovering errors.
- ZERO auto-submit: never submit or confirm review. Only a human submits outside ACE Lab.
