# Human Submission Checklist

ZERO auto-submit. Only a human may submit on WorldQuant BRAIN. Verify every requirement for the exact expression version, settings, account, region, universe, delay, and track.

| Requirement | Regular | Power Pool | Atom | SuperAlpha |
|---|---|---|---|---|
| Expression & scope match | Exact expression + 13 settings match latest report | Same + FastExpr only | Same + single dataset (`same_dataset_only`) | Exact `SELECTION` + `COMBO` + `selection_limit`/`handling` |
| Native BRAIN checks | All applicable IS checks PASS | Same + Sharpe >= 1.0 & theme verified | Estimate-only until live rules verified | All applicable IS checks PASS, `>= 10` components |
| Complexity / diversity | Record op & field counts | `net_ops <= 8` (`ts_backfill`/`group_backfill` free), `<= 3` non-grouping fields | Record single dataset ID | Zero `group_*` in combo; audit `effective_groups` |
| Correlation evidence | Fresh Self & Prod corr (`|r| < 0.70`) for exact version | Fresh PP corr (`< 0.50`) + Self/Prod as required | Record Self/Prod + note live Atom gap | Fresh Self/Prod corr (`|r| < 0.70`) |
| Documentation | Hypothesis + failure notes + holdout check | Trimmed description `>= 100` chars for `PURE_PP` | Hypothesis + dataset concentration | Selection rationale + constituent manifest date |

Rules:
- Absent inapplicable Power Pool checks never lock a `REGULAR`-only candidate.
- Missing or outdated correlation evidence (e.g. from an earlier expression revision) blocks readiness until freshly verified.
- When every applicable item is `PASS` with dated evidence, mark `"ready for human decision"` and STOP. Only a human submits outside ACE Lab.
