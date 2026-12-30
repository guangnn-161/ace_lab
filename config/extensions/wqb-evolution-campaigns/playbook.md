# Evolution & Multi-Engine Campaign Playbook

Always coordinate campaigns through unified Master systems — use [campaign and controller guide](references/campaign-and-controller-guide.md) to pick the right engine, budget cap, and hot-swap boundary.

1. Call `ace_lab_lab_overview` to inspect active Master Regular and Master SuperAlphas runs, remaining budgets (`send_cap`, `catalog_cap`, `preview_cap`), and pending approvals.
2. For Regular/Power Pool/Atom search, delegate mechanics to `wqb-master-regular`: inspect `ace_lab_master_strategies`, reuse historical winners via `ace_lab_master_import_history`, seal a quote via `ace_lab_master_quote`, and propose starts/switches via `ace_lab_master_propose_*`.
3. For SuperAlpha selection/combo/MAP-Elites search, delegate mechanics to `wqb-master-super` (strictly single-sim, concurrency <= 3, >= 10 components).
4. Evaluate cost ROI and stagnation before switching engines: compare `cache_hits` vs `fresh`, survivors per simulation, and whether lineage has collapsed into one dataset or operator family.
5. Switch engines ONLY at round boundaries via reviewed proposals (`ace_lab_master_propose_switch_strategy` or `ace_lab_super_propose_switch_strategy`) with an explicit `reason` and preserved `term_ids`.
6. Use `ace_lab_studio_triage` only for inspecting legacy controller runs. Never bypass human quote approval or submit alphas automatically.
