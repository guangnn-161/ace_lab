# Master Regular Payload Recipes

Use these exact JSON shapes when calling `ace_lab_master_*` tools. Always supply a unique `request_id` (`[A-Za-z0-9_-]{1,128}`) and the latest `expected_revision` from `ace_lab_master_run` (or the previous mutating call's response).

## `ace_lab_master_create_run` (full 13-field `Scope`)

```json
{
  "request_id": "mr-create-001",
  "draft": {
    "strategy_id": "staged_batch",
    "seed": 42,
    "track": "REGULAR",
    "send_cap": 100,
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

Optional `draft.policy.auto_feed_spec` takes the same constraint object as the feed below. The engine uses it on start or resume with an empty stage queue and remaining `send_cap`. `draft.policy.batch_size` and `draft.policy.concurrency` override the default 10-pack and 10 concurrent requests when the user requests it.

## `ace_lab_master_feed`

```json
{
  "run_id": "<run_id>",
  "request_id": "mr-feed-preview-001",
  "expected_revision": 0,
  "scope_ids": ["<scope_id>"],
  "dataset_ids": [],
  "field_ids": [],
  "preview": true,
  "spec": {
    "strategy": "auto",
    "count": 100,
    "pack_multiple": 10,
    "max_ops": 6,
    "single_dataset": true,
    "underutilized_only": true,
    "min_coverage": 0.60,
    "field_novelty": "any"
  }
}
```

Supported `spec.strategy` values are `auto`, `forge`, `ortho_inner_rank`, `composite`, `group_neutral`, `evolution`, `path_relink`, `vns`, `tpe_tune`, and `rescue_tuner`.
Size every batch to >=100 per scope in multiples of 10 (up to 500 per feed) to saturate 10-pack multi-sim slots. Set `max_ops >= 9` for `composite`. Empty ID lists enable catalog discovery. Set `field_novelty` to `platform_virgin` or `locally_untested` only when the hypothesis calls for it.
Stage with `preview: false`, a fresh `request_id`, and the current revision. Repeat trials of the same canonical AST require different effective settings by default.

## `ace_lab_master_import_history`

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
