# Evolution & Multi-Engine Campaign Playbook

Always coordinate campaigns through unified Master systems — use [campaign and controller guide](references/campaign-and-controller-guide.md) to pick the right engine, budget cap, and hot-swap boundary.

1. Call `ace_lab_lab_overview` to inspect active Master Regular and Master SuperAlphas runs, remaining budgets (`send_cap`, `catalog_cap`, `preview_cap`), and pending approvals.
2. For Regular, Power Pool, or ATOM, preview and stage with `ace_lab_master_feed(..., spec={...})`. Start with `strategy: evolution` to use local evidence, or select `path_relink`, `vns`, `tpe_tune`, or `rescue_tuner` for a focused pass. Start from `auto` when evidence is thin. Set `draft.policy.auto_feed_spec` to opt into an empty-queue refill at start or resume.
3. For SuperAlpha selection/combo/MAP-Elites search, delegate mechanics to `wqb-master-super` (strictly single-sim, concurrency <= 3, >= 10 components).
4. Compare `cache_hits` with `fresh`, survivors per simulation, and lineage diversity. Use `by_strategy`, `by_family`, `by_dataset`, and `skipped_duplicates` to refine the next feed. Leave allocation, parent selection, typed mutations, and settings ranking to the native engine.
5. Switch engines ONLY at round boundaries via reviewed proposals (`ace_lab_master_propose_switch_strategy` or `ace_lab_super_propose_switch_strategy`) with an explicit `reason` and preserved `term_ids`.
6. Preflight and seal a quote as described in `wqb-master-regular` or `wqb-master-super`, then use the matching proposal tool. Follow Approvals and keep final submission human-only.
