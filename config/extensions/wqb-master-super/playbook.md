# Master SuperAlphas Playbook

Use this playbook for all SuperAlpha design, selection screening, combo weighting, adaptive MAP-Elites search, and local source sensitivity analysis. Consult [syntax and safety](references/super-syntax-and-safety.md) for hard `SELECTION`/`COMBO` rules and [payload recipes](references/super-payload-recipes.md) for exact JSON schemas.

## 1. Inspect state & vocabulary (read-only)

1. Call `ace_lab_lab_overview` to inspect BRAIN session status, total Regular/Super results, and active runs.
2. Call `ace_lab_super_vocab` to fetch exact live `SELECTION` attributes, `COMBO` operators, `STAT_MEMBERS`, `min_components` (`10`), and `max_concurrency` (`3`).
3. Call `ace_lab_super_strategies` to inspect all 5 swappable engines: `staged_grid`, `adaptive_tpe_map`, `selection_sweep`, `combo_evolution`, `source_sensitivity`.
4. Inspect runs and evidence with `ace_lab_super_runs`, `ace_lab_super_run`, `ace_lab_super_components`, `ace_lab_super_pairs`, `ace_lab_super_evaluations`, `ace_lab_super_map`, `ace_lab_super_rounds`, `ace_lab_super_manifests`, and `ace_lab_super_evidence`.

## 2. Draft, validate, expand & analyze locally (0 BRAIN spend)

1. Call `ace_lab_super_create_run` with scopes, `strategy_id`, `send_cap`, `preview_cap`, and `max_rounds`.
2. Reuse past SuperAlphas via `ace_lab_super_import_history` (imports `SimResult` where `alpha_source == 'super'` and `super_adaptive` trials for instant cache hits and parent seeds).
3. Expand selection templates with `ace_lab_super_expand_templates` and check every expression offline with `ace_lab_super_validate`.
4. Stage validated selections & combos with `ace_lab_super_stage` (`auto_pair=true` builds unique `(selection, combo, scope)` pairs).
5. Run local 0-BRAIN-spend constituent concentration studies with `ace_lab_super_source_manifest` (computes `effective_groups`, `largest_group`, `largest_share`, and diffs vs baseline — never hits BRAIN).
6. Seal quotes with `ace_lab_super_quote` using `purpose`: `ROUND`, `SELECTION_PREVIEW`, or `SOURCE_SENSITIVITY`.

## 3. Request human approval (`propose` tools only)

Never run live spend or state transitions directly. Queue one of the 7 proposals for the Approvals rail:

- `ace_lab_super_propose_start` — start one quoted single-sim round (max concurrency `3`, no multi-sim)
- `ace_lab_super_propose_pause` — drain and pause an active run
- `ace_lab_super_propose_resume` — recover or start the next quoted round
- `ace_lab_super_propose_stop` — stop new dispatches and keep receipts
- `ace_lab_super_propose_switch_strategy` — hot-swap between the 5 engines at a round boundary
- `ace_lab_super_propose_reconcile` — settle an uncertain receipt via GET-only reads
- `ace_lab_super_propose_preview_selections` — run guarded BRAIN component-count checks (`>= 10` usable rule) within `preview_cap`

## 4. Recommended workflow rotation

1. `selection_sweep` -> confirm broad selections with `component_count >= 10` (`own &&` when combining your own alphas).
2. `combo_evolution` -> evolve compound `s = generate_stats(alpha)` combo weights over usable selections.
3. `adaptive_tpe_map` -> explore Selection complexity (/8) × Combo operator count (/10) in the 8×8 MAP-Elites grid.
4. `staged_grid` -> evaluate clean finalists (and inverted `-1 * (<combo>)` candidates).
5. `source_sensitivity` -> audit declared member concentration locally before handing `ace_lab_super_evidence` to the human researcher.

ZERO auto-submit: never call submit endpoints. Only a human submits on WorldQuant BRAIN.
