# Master SuperAlphas Payload Recipes

Always pass a unique `request_id` (`[A-Za-z0-9_-]{1,128}`) and the latest `expected_revision` from `ace_lab_super_run`.

## `ace_lab_super_create_run`

```json
{
  "request_id": "ms-create-001",
  "draft": {
    "strategy_id": "selection_sweep",
    "params": { "min_components": 10 },
    "seed": 42,
    "send_cap": 15,
    "preview_cap": 20,
    "max_rounds": 3,
    "scopes": [
      {
        "instrument": "EQUITY",
        "region": "USA",
        "delay": 1,
        "universe": "ILLIQUID_MINVOL1M",
        "neutralization": "FAST",
        "decay": 10,
        "truncation": 0.08,
        "test_period": "P0Y0M0D",
        "selection_limit": 1000,
        "selection_handling": "POSITIVE"
      }
    ]
  }
}
```

## `ace_lab_super_validate` & `ace_lab_super_expand_templates`

```json
{
  "selections": ["own && turnover < 0.7 && long_count > 100"],
  "combos": ["s = generate_stats(alpha); rank(ts_mean(s.returns, 250))"],
  "own_only": true
}
```

```json
{
  "templates": ["own && category == \"{cat}\" && turnover < {to}"],
  "variables": { "cat": ["FUNDAMENTAL", "ANALYST", "PRICE_MOMENTUM"], "to": ["0.5", "0.7"] },
  "paired": [],
  "max_expressions": 50
}
```

## `ace_lab_super_stage`

```json
{
  "run_id": "<run_id>",
  "request_id": "ms-stage-001",
  "expected_revision": 0,
  "selections": ["own && turnover < 0.7"],
  "combos": ["1", "s = generate_stats(alpha); rank(ts_mean(s.returns, 250))"],
  "scope_ids": ["<scope_id>"],
  "own_only": true,
  "auto_pair": true
}
```

## `ace_lab_super_source_manifest` (0 BRAIN spend)

```json
{
  "run_id": "<run_id>",
  "request_id": "ms-manifest-001",
  "expected_revision": 1,
  "study_key": "cohort-usa-v1",
  "as_of": "2026-12-29T00:00:00Z",
  "selection": "own && turnover < 0.7",
  "combo": "1",
  "scope_id": "<scope_id>",
  "members": [
    { "id": "a1", "group": "fundamental", "weight": "0.1" },
    { "id": "a2", "group": "fundamental", "weight": "0.1" }
  ],
  "excluded": []
}
```
(Provide >= 10 distinct members with non-zero weights.)

## `ace_lab_super_quote` & `ace_lab_super_propose_switch_strategy`

```json
{
  "run_id": "<run_id>",
  "request_id": "ms-quote-001",
  "expected_revision": 2,
  "selection": {
    "purpose": "ROUND",
    "scope_ids": ["<scope_id>"],
    "pair_ids": ["<pair_id>"],
    "proposal_cap": 6
  }
}
```

```json
{
  "run_id": "<run_id>",
  "expected_revision": 3,
  "title": "Switch SuperAlpha run to adaptive TPE + MAP-Elites",
  "idempotency_key": "ms-switch-tpe-001",
  "strategy_id": "adaptive_tpe_map",
  "params": { "explore_trials": 6 },
  "seed": 42,
  "reason": "Selection sweep produced usable selections with >= 10 components."
}
```
