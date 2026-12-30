# Master Regular Payload Recipes

Use these exact JSON shapes when calling `ace_lab_master_*` tools. Always supply a unique `request_id` (`[A-Za-z0-9_-]{1,128}`) and the latest `expected_revision` from `ace_lab_master_run` (or the previous mutating call's response).

## `ace_lab_master_create_run` (full 13-field `Scope`)

```json
{
  "request_id": "mr-create-001",
  "draft": {
    "strategy_id": "staged_batch",
    "params": { "broaden": 2, "invert": true },
    "seed": 42,
    "track": "REGULAR",
    "send_cap": 20,
    "catalog_cap": 10,
    "max_rounds": 3,
    "scopes": [
      {
        "instrument": "EQUITY",
        "region": "USA",
        "delay": 1,
        "universe": "TOP3000",
        "neutralization": "SUBINDUSTRY",
        "decay": 4,
        "truncation": 0.08,
        "test_period": "P0Y0M0D",
        "pasteurization": "ON",
        "unit_handling": "VERIFY",
        "nan_handling": "OFF",
        "max_trade": "OFF",
        "visualization": false
      }
    ]
  }
}
```

Valid `strategy_id` values & optional `params`:
- `staged_batch`: `{"broaden": 0..7, "invert": bool}`
- `evolution`: `{"population_size": 1..256, "path_cap": 0..40}`
- `memetic`: `{"mixed": bool, "local_cap": 1..1000}`
- `forge`: `{"per_dataset": 1..128}`
- `closed_loop`: `{"action_limit": 1..100}`
- `rescue_tuner`: `{"steps": 1..3}`
- `transfer`: `{"target_scope_ids": ["scope_id_1"]}`

## `ace_lab_master_stage_candidates` & `ace_lab_master_import_history`

```json
{
  "run_id": "<run_id>",
  "request_id": "mr-stage-001",
  "expected_revision": 0,
  "scope_ids": ["<scope_id>"],
  "expressions": ["rank(ts_delta(close, 5) / ts_std_dev(close, 20))"]
}
```

```json
{
  "run_id": "<run_id>",
  "request_id": "mr-import-001",
  "expected_revision": 1,
  "sources": [{ "kind": "sim_results", "ref": "<alpha_or_id>" }],
  "dry_run": true
}
```

Allowed `sources[].kind`: `sim_results`, `trials`, `mp_evaluation`.

## `ace_lab_master_quote` (`selection` discriminated by `purpose`)

`ROUND`:
```json
{
  "run_id": "<run_id>",
  "request_id": "mr-quote-001",
  "expected_revision": 2,
  "selection": {
    "purpose": "ROUND",
    "scope_ids": ["<scope_id>"],
    "candidate_ids": ["<candidate_id>"],
    "term_ids": [],
    "proposal_cap": 10
  }
}
```

`VERIFY` (requires >= 2 `scope_ids`):
```json
{
  "run_id": "<run_id>",
  "request_id": "mr-quote-verify-001",
  "expected_revision": 3,
  "selection": {
    "purpose": "VERIFY",
    "study_id": 1,
    "candidate_ids": ["<candidate_id>"],
    "scope_ids": ["<scope_id_1>", "<scope_id_2>"]
  }
}
```

`CATALOG`:
```json
{
  "run_id": "<run_id>",
  "request_id": "mr-quote-cat-001",
  "expected_revision": 4,
  "selection": {
    "purpose": "CATALOG",
    "scope_ids": ["<scope_id>"],
    "dataset_ids": ["fundamental6"],
    "max_requests": 4
  }
}
```

## `ace_lab_master_propose_switch_strategy`

```json
{
  "run_id": "<run_id>",
  "expected_revision": 5,
  "title": "Switch run to Memetic combination",
  "idempotency_key": "mr-switch-memetic-001",
  "strategy_id": "memetic",
  "params": { "mixed": true, "local_cap": 50 },
  "seed": 42,
  "term_ids": ["<term_id_1>", "<term_id_2>"],
  "reason": "Combine verified IMPORTED_SIGNAL terms from Round 1."
}
```
