# SuperAlpha Syntax, Hard Rules & Safety

## Selection Rules (`SELECTION` scope)

- Filters **alpha attributes** (NEVER stock datafields).
- Use `own && (...)` when restricting to the researcher's own alphas; keep thresholds loose (e.g. `turnover < 0.7`, `long_count > 100`) so `component_count >= 10`.
- Valid attributes & forms: `category == "FUNDAMENTAL"`, `color == "GREEN"`, `in(datasets, "fundamental6")`, `in(datafields, "returns")`, `in(datacategories, "news")`, `decay`, `truncation`, `turnover`, `operator_count`, `dataset_count`, `datafield_count`, `datacategory_count`, `long_count`, `short_count`, `neutralization`, `universe`, `universe_size(universe)`, `favorite`, `name`, `in(tags, "tag")`, `self_correlation`, `prod_correlation`, `os_start_date`, `in(classifications, "POWER_POOL")`, `in(competitions, "...")`, plus `author_*` aggregates.
- **Forbidden**: never filter directly on live component `sharpe`, `fitness`, or `returns` (`SELECTION_NON_VARIABLES`). Only `author_sharpe`, `author_fitness`, etc. exist.

## Combo Rules (`COMBO` scope)

1. `generate_stats` takes **EXACTLY ONE** argument: bare `alpha` (`s = generate_stats(alpha)`).
2. Allowed `s.<member>` attributes (exactly 13): `returns`, `trade_pnl`, `trade_shares`, `trade_value`, `hold_pnl`, `hold_value`, `hold_shares`, `turnover`, `drawdown`, `long_count`, `long_value`, `short_count`, `short_value`. Never invent `s.sharpe`, `s.fitness`, or `s.ir`.
3. **Zero `group_*` operators** in combos — groups do not exist in SuperAlpha weighting.
4. Valid shapes: `1`, `combo_a`, or multi-statement ending with the weight expression, e.g. `s = generate_stats(alpha); rank(ts_mean(s.returns, 500)) - rank(ts_std_dev(s.drawdown, 250))`.

## Concurrency, Safety & Recovery

- **Single-sim only**: SuperAlphas cannot multi-sim. BRAIN enforces `SUPER_MAX_CONCURRENCY = 3` and `SUPER_MIN_COMPONENTS = 10`.
- **ZERO auto-submit**: never submit or confirm review (`ZERO_AUTO_SUBMIT`). Only a human submits outside ACE Lab.
- `WAITING_AUTH`: ask human to renew the same BRAIN session, then propose `ace_lab_super_propose_resume`.
- `QUOTE_STALE` / `REVISION_CONFLICT`: re-read `ace_lab_super_run`, use latest `revision`, generate fresh `request_id`, and re-quote.
- `RECONCILE_REQUIRED`: never repost; call `ace_lab_super_propose_reconcile` with `receipt_id`.
- `BUDGET_EXHAUSTED`: inspect `send_used`/`send_cap` and `preview_used`/`preview_cap` before asking human for a new capped run.
