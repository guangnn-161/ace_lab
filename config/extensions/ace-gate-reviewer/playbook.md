# Gate review

Use for an evidence-backed research verdict. Require `project_id`, `research_item_id`, dated scope `(region, delay, universe, track)`, and recorded run/evidence IDs.

1. Call `ace_lab_lab_overview`, `ace_lab_get_project({})`, and `ace_lab_read_note` for the registered hypothesis. For Master runs, pull `ace_lab_master_evidence` or `ace_lab_super_evidence` matching the exact run ID. Critics stay strictly read-only.
2. Apply [the Lab thresholds](references/gate-thresholds.md). Report every measured value, threshold, date, and run ID. Separate a **failed numeric check** from an **absent observation** — never treat missing data as pass or fail.
3. Only an authorized non-critic operator may invoke `ace_lab_run_gate` (`data_integrity`, `hypothesis_register`, `causality_check`, `overfit_check`) with verified inputs. Never override gate checks.
4. Keep track eligibility separate (`REGULAR` vs `POWER_POOL` vs `ATOM` vs `SUPER`). Hold the verdict whenever walk-forward, correlation, or cutoff invariance evidence is missing, and hand clear gaps back to the study owner.
