"""SQLite storage for the standalone engine. Only the tables below are migratable."""

import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .alpha_migrations import apply_schema, migrate_alpha_db, needs_migration
from .fastexpr import SIGNATURES

# Keep constraints within the subset. External receipt, policy and quote IDs are opaque.
# ms_manifests follows ms_source_manifests. Map cells and evidence are local extensions.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_dataset_concepts (
  dataset_id VARCHAR NOT NULL,
  name VARCHAR NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  category VARCHAR NOT NULL DEFAULT '',
  subcategory VARCHAR NOT NULL DEFAULT '',
  first_seen FLOAT NOT NULL DEFAULT 0,
  last_seen FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (dataset_id)
);

CREATE TABLE IF NOT EXISTS catalog_dataset_availability (
  id INTEGER NOT NULL,
  dataset_id VARCHAR NOT NULL,
  instrument VARCHAR NOT NULL DEFAULT '',
  region VARCHAR NOT NULL DEFAULT '',
  delay INTEGER NOT NULL DEFAULT 0,
  universe VARCHAR NOT NULL DEFAULT '',
  coverage FLOAT NOT NULL DEFAULT 0,
  value_score FLOAT NOT NULL DEFAULT 0,
  alpha_count INTEGER NOT NULL DEFAULT 0,
  available BOOLEAN NOT NULL DEFAULT 1,
  last_verified FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  CONSTRAINT uq_catalog_dataset_context UNIQUE (dataset_id, instrument, region, delay, universe)
);

CREATE TABLE IF NOT EXISTS catalog_field_concepts (
  field_id VARCHAR NOT NULL,
  dataset_id VARCHAR NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  type VARCHAR NOT NULL DEFAULT '',
  prefix VARCHAR NOT NULL DEFAULT '',
  nature VARCHAR NOT NULL DEFAULT '',
  first_seen FLOAT NOT NULL DEFAULT 0,
  last_seen FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (field_id)
);

CREATE TABLE IF NOT EXISTS catalog_field_availability (
  id INTEGER NOT NULL,
  field_id VARCHAR NOT NULL,
  instrument VARCHAR NOT NULL DEFAULT '',
  region VARCHAR NOT NULL DEFAULT '',
  delay INTEGER NOT NULL DEFAULT 0,
  universe VARCHAR NOT NULL DEFAULT '',
  coverage FLOAT NOT NULL DEFAULT 0,
  date_coverage FLOAT NOT NULL DEFAULT 0,
  alpha_count INTEGER NOT NULL DEFAULT 0,
  is_virgin BOOLEAN NOT NULL DEFAULT 0,
  available BOOLEAN NOT NULL DEFAULT 1,
  last_verified FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  CONSTRAINT uq_catalog_field_context UNIQUE (field_id, instrument, region, delay, universe)
);

CREATE TABLE IF NOT EXISTS operator_ref (
  name VARCHAR NOT NULL,
  scope VARCHAR NOT NULL DEFAULT 'REGULAR',
  signature VARCHAR NOT NULL DEFAULT '',
  params_json TEXT NOT NULL DEFAULT '{}',
  example TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  user_edited BOOLEAN NOT NULL DEFAULT 0,
  updated_at FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (name)
);

CREATE TABLE IF NOT EXISTS saved_templates (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, template_text TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_hypotheses (
  id INTEGER NOT NULL,
  fingerprint VARCHAR NOT NULL DEFAULT '',
  created_at FLOAT NOT NULL DEFAULT 0,
  updated_at FLOAT NOT NULL DEFAULT 0,
  title TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL DEFAULT '{}',
  context_json TEXT NOT NULL DEFAULT '{}',
  use_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS sim_results (
  id INTEGER NOT NULL,
  created_at FLOAT NOT NULL DEFAULT 0,
  alpha_id VARCHAR NOT NULL DEFAULT '',
  expression TEXT NOT NULL DEFAULT '',
  region VARCHAR NOT NULL DEFAULT '',
  delay INTEGER NOT NULL DEFAULT 0,
  universe VARCHAR NOT NULL DEFAULT '',
  neutralization VARCHAR NOT NULL DEFAULT '',
  sharpe FLOAT,
  fitness FLOAT,
  turnover FLOAT,
  returns FLOAT,
  margin FLOAT,
  drawdown FLOAT,
  self_corr FLOAT,
  prod_corr FLOAT,
  powerpool_corr FLOAT,
  tests_failed INTEGER NOT NULL DEFAULT 0,
  passed_gate BOOLEAN NOT NULL DEFAULT 0,
  gate_reasons TEXT NOT NULL DEFAULT '',
  n_ops INTEGER NOT NULL DEFAULT 0,
  tagged VARCHAR NOT NULL DEFAULT '',
  test_period VARCHAR NOT NULL DEFAULT '',
  inversion_candidate BOOLEAN NOT NULL DEFAULT 0,
  evidence_json TEXT NOT NULL DEFAULT '{}',
  metrics_json TEXT NOT NULL DEFAULT '{}',
  transfer_study_id INTEGER NOT NULL DEFAULT 0,
  alpha_owner VARCHAR DEFAULT '' NOT NULL,
  alpha_source VARCHAR DEFAULT '' NOT NULL,
  configuration_json TEXT DEFAULT '{}' NOT NULL,
  PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS sim_trial_ledger (
  id INTEGER PRIMARY KEY,
  owner TEXT NOT NULL,
  experiment_kind TEXT NOT NULL,
  canonical_ast_hash TEXT NOT NULL,
  core_hash TEXT NOT NULL,
  effective_settings_hash TEXT NOT NULL,
  expression TEXT NOT NULL,
  settings_json TEXT NOT NULL CHECK(json_valid(settings_json)),
  status TEXT NOT NULL,
  alpha_id TEXT,
  run_id TEXT,
  source TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE(owner, experiment_kind, canonical_ast_hash, effective_settings_hash)
) STRICT;
CREATE INDEX IF NOT EXISTS trial_alpha ON sim_trial_ledger(owner, alpha_id);

CREATE TABLE IF NOT EXISTS account_alpha_snapshots (
  alpha_id VARCHAR NOT NULL,
  created_at FLOAT NOT NULL DEFAULT 0,
  fetched_at FLOAT NOT NULL DEFAULT 0,
  status VARCHAR NOT NULL DEFAULT '',
  region VARCHAR NOT NULL DEFAULT '',
  delay INTEGER NOT NULL DEFAULT 0,
  universe VARCHAR NOT NULL DEFAULT '',
  expression TEXT NOT NULL DEFAULT '',
  operators_json TEXT NOT NULL DEFAULT '{}',
  fields_json TEXT NOT NULL DEFAULT '{}',
  datasets_json TEXT NOT NULL DEFAULT '{}',
  metrics_json TEXT NOT NULL DEFAULT '{}',
  payload_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (alpha_id)
);

CREATE TABLE IF NOT EXISTS usage (
  id INTEGER NOT NULL,
  kind VARCHAR NOT NULL DEFAULT '',
  "key" VARCHAR NOT NULL DEFAULT '',
  region VARCHAR NOT NULL DEFAULT '',
  count INTEGER NOT NULL DEFAULT 0,
  sum_abs_fitness FLOAT NOT NULL DEFAULT 0,
  last_at FLOAT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  CONSTRAINT uq_usage UNIQUE (kind, "key", region)
);

CREATE TABLE IF NOT EXISTS job_runs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, message TEXT DEFAULT '',
    done INTEGER DEFAULT 0, total INTEGER DEFAULT 0, error TEXT DEFAULT '',
    result_json TEXT DEFAULT '{}', checkpoint_json TEXT DEFAULT '{}',
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS mr_runs (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  project_ref TEXT NOT NULL CHECK(length(trim(project_ref))>0),
  state TEXT NOT NULL CHECK(state IN ('DRAFT','RUNNING','DRAINING','PAUSED','WAITING_AUTH','RECONCILE_REQUIRED','STOPPED','COMPLETED')),
  revision INTEGER NOT NULL CHECK(revision>=0),
  strategy_id TEXT NOT NULL CHECK(strategy_id IN ('staged_batch','evolution','memetic','forge','closed_loop','rescue_tuner','transfer')),
  config_version INTEGER NOT NULL CHECK(config_version>=1),
  track TEXT NOT NULL CHECK(track IN ('REGULAR','POWER_POOL','ATOM')),
  send_cap INTEGER NOT NULL CHECK(send_cap>=0),
  send_used INTEGER NOT NULL CHECK(send_used>=0),
  catalog_cap INTEGER NOT NULL CHECK(catalog_cap>=0),
  catalog_used INTEGER NOT NULL CHECK(catalog_used>=0),
  policy_json TEXT NOT NULL CHECK(json_valid(policy_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  updated_at INTEGER NOT NULL CHECK(updated_at>=0),
  PRIMARY KEY(owner,id),
  CHECK(send_used<=send_cap AND catalog_used<=catalog_cap),
  CHECK(updated_at>=created_at),
  FOREIGN KEY(owner,id,config_version,strategy_id) REFERENCES mr_strategy_configs(owner,run_id,version,strategy_id) DEFERRABLE INITIALLY DEFERRED
) STRICT;

CREATE TABLE IF NOT EXISTS mr_rounds (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  round_no INTEGER NOT NULL CHECK(round_no>=1),
  job_id TEXT NOT NULL DEFAULT '',
  strategy_id TEXT NOT NULL CHECK(length(trim(strategy_id))>0),
  state TEXT NOT NULL CHECK(state IN ('RUNNING','COMPLETED','PAUSED','STOPPED','WAITING_AUTH','FAILED')),
  staged_count INTEGER NOT NULL DEFAULT 0 CHECK(staged_count>=0),
  dispatched_count INTEGER NOT NULL DEFAULT 0 CHECK(dispatched_count>=0),
  evaluated_count INTEGER NOT NULL DEFAULT 0 CHECK(evaluated_count>=0),
  passed_count INTEGER NOT NULL DEFAULT 0 CHECK(passed_count>=0),
  failed_count INTEGER NOT NULL DEFAULT 0 CHECK(failed_count>=0),
  error_count INTEGER NOT NULL DEFAULT 0 CHECK(error_count>=0),
  summary_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(summary_json)),
  started_at INTEGER NOT NULL CHECK(started_at>=0),
  finished_at INTEGER,
  PRIMARY KEY(owner, id),
  FOREIGN KEY(owner, run_id) REFERENCES mr_runs(owner, id) ON DELETE RESTRICT,
  UNIQUE(owner, run_id, round_no)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_run_scopes (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  instrument TEXT NOT NULL CHECK(length(trim(instrument))>0),
  region TEXT NOT NULL CHECK(length(trim(region))>0),
  delay INTEGER NOT NULL CHECK(delay>=0),
  universe TEXT NOT NULL CHECK(length(trim(universe))>0),
  settings_json TEXT NOT NULL CHECK(json_valid(settings_json)),
  scope_hash TEXT NOT NULL CHECK(length(trim(scope_hash))>0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES mr_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,scope_hash),
  UNIQUE(owner,run_id,id)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_candidates (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  expression TEXT NOT NULL CHECK(length(trim(expression))>0),
  canonical TEXT NOT NULL CHECK(length(trim(canonical))>0),
  key_version TEXT NOT NULL CHECK(length(trim(key_version))>0),
  key_hash TEXT NOT NULL CHECK(length(trim(key_hash))>0),
  core_hash TEXT NOT NULL CHECK(length(trim(core_hash))>0),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  UNIQUE(owner,key_version,key_hash,canonical)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_run_candidates (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  scope_id TEXT NOT NULL CHECK(length(trim(scope_id))>0),
  candidate_id TEXT NOT NULL CHECK(length(trim(candidate_id))>0),
  state TEXT NOT NULL CHECK(state IN ('STAGED','EXCLUDED','QUARANTINED','EVALUATED')),
  reasons_json TEXT NOT NULL CHECK(json_valid(reasons_json)),
  added_at INTEGER NOT NULL CHECK(added_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id,scope_id) REFERENCES mr_run_scopes(owner,run_id,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,candidate_id) REFERENCES mr_candidates(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,scope_id,candidate_id)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_evaluations (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  candidate_id TEXT NOT NULL CHECK(length(trim(candidate_id))>0),
  scope_id TEXT NOT NULL CHECK(length(trim(scope_id))>0),
  trial_key TEXT NOT NULL CHECK(length(trim(trial_key))>0),
  attempt_key TEXT NOT NULL CHECK(length(trim(attempt_key))>0),
  alpha_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('PASS','FAIL','PENDING','ERROR','CONFLICT')),
  partition TEXT NOT NULL CHECK(partition IN ('TRAIN','VALIDATION','FINAL','UNKNOWN')),
  metrics_json TEXT NOT NULL CHECK(json_valid(metrics_json)),
  checks_json TEXT NOT NULL CHECK(json_valid(checks_json)),
  payload_hash TEXT NOT NULL CHECK(length(trim(payload_hash))>0),
  observed_at INTEGER NOT NULL CHECK(observed_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,candidate_id) REFERENCES mr_candidates(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,scope_id) REFERENCES mr_run_scopes(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,candidate_id,scope_id,trial_key,attempt_key,payload_hash),
  UNIQUE(owner,id,candidate_id)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_evidence (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  evaluation_id TEXT,
  receipt_id TEXT,
  kind TEXT NOT NULL CHECK(length(trim(kind))>0),
  digest TEXT NOT NULL CHECK(length(trim(digest))>0),
  payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
  recorded_at INTEGER NOT NULL CHECK(recorded_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES mr_runs(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,evaluation_id) REFERENCES mr_evaluations(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,kind,digest)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_terms (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  evaluation_id TEXT NOT NULL CHECK(length(trim(evaluation_id))>0),
  ordinal INTEGER NOT NULL CHECK(ordinal>=1),
  expression TEXT NOT NULL CHECK(length(trim(expression))>0),
  fields_json TEXT NOT NULL CHECK(json_valid(fields_json)),
  provenance_json TEXT NOT NULL CHECK(json_valid(provenance_json)),
  pnl_json TEXT NOT NULL CHECK(json_valid(pnl_json)),
  state TEXT NOT NULL CHECK(state IN ('VERIFIED','EXCLUDED')),
  reasons_json TEXT NOT NULL CHECK(json_valid(reasons_json)),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,evaluation_id) REFERENCES mr_evaluations(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,evaluation_id,ordinal)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_sources (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  candidate_id TEXT NOT NULL CHECK(length(trim(candidate_id))>0),
  evaluation_id TEXT,
  source_kind TEXT NOT NULL CHECK(length(trim(source_kind))>0),
  source_ref TEXT NOT NULL CHECK(length(trim(source_ref))>0),
  digest TEXT NOT NULL CHECK(length(trim(digest))>0),
  provenance_json TEXT NOT NULL CHECK(json_valid(provenance_json)),
  recorded_at INTEGER NOT NULL CHECK(recorded_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,candidate_id) REFERENCES mr_candidates(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,evaluation_id,candidate_id) REFERENCES mr_evaluations(owner,id,candidate_id) ON DELETE RESTRICT,
  UNIQUE(owner,source_kind,source_ref,digest)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_strategy_configs (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  version INTEGER NOT NULL CHECK(version>=1),
  strategy_id TEXT NOT NULL CHECK(strategy_id IN ('staged_batch','evolution','memetic','forge','closed_loop','rescue_tuner','transfer')),
  seed INTEGER NOT NULL CHECK(seed>=0),
  params_json TEXT NOT NULL CHECK(json_valid(params_json)),
  calibration_json TEXT NOT NULL CHECK(json_valid(calibration_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES mr_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,version),
  UNIQUE(owner,run_id,version,strategy_id)
) STRICT;

CREATE TABLE IF NOT EXISTS mr_transitions (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  request_id TEXT NOT NULL CHECK(length(trim(request_id))>0),
  request_hash TEXT NOT NULL CHECK(length(trim(request_hash))>0),
  actor TEXT NOT NULL CHECK(length(trim(actor))>0),
  event TEXT NOT NULL CHECK(length(trim(event))>0),
  revision INTEGER NOT NULL CHECK(revision>=0),
  detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
  response_json TEXT NOT NULL CHECK(json_valid(response_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES mr_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,request_id),
  UNIQUE(owner,run_id,revision)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ms_runs (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  project_ref TEXT NOT NULL CHECK(length(trim(project_ref))>0),
  state TEXT NOT NULL CHECK(state IN ('DRAFT','RUNNING','DRAINING','PAUSED','WAITING_AUTH','RECONCILE_REQUIRED','STOPPED','COMPLETED')),
  revision INTEGER NOT NULL CHECK(revision>=0),
  strategy_id TEXT NOT NULL CHECK(strategy_id IN ('staged_grid','adaptive_tpe_map','selection_sweep','combo_evolution','source_sensitivity')),
  config_version INTEGER NOT NULL CHECK(config_version>=1),
  send_cap INTEGER NOT NULL CHECK(send_cap>=0),
  send_used INTEGER NOT NULL CHECK(send_used>=0),
  preview_cap INTEGER NOT NULL CHECK(preview_cap>=0),
  preview_used INTEGER NOT NULL CHECK(preview_used>=0),
  max_rounds INTEGER NOT NULL CHECK(max_rounds>=1),
  policy_json TEXT NOT NULL CHECK(json_valid(policy_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  updated_at INTEGER NOT NULL CHECK(updated_at>=0),
  PRIMARY KEY(owner,id),
  CHECK(send_used<=send_cap AND preview_used<=preview_cap),
  CHECK(updated_at>=created_at)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_run_scopes (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  instrument TEXT NOT NULL CHECK(length(trim(instrument))>0),
  region TEXT NOT NULL CHECK(length(trim(region))>0),
  delay INTEGER NOT NULL CHECK(delay>=0),
  universe TEXT NOT NULL CHECK(length(trim(universe))>0),
  neutralization TEXT NOT NULL CHECK(length(trim(neutralization))>0),
  decay INTEGER NOT NULL CHECK(decay>=0),
  truncation REAL NOT NULL CHECK(truncation>=0 AND truncation<=1),
  test_period TEXT NOT NULL CHECK(length(trim(test_period))>0),
  selection_limit INTEGER NOT NULL CHECK(selection_limit>=10),
  selection_handling TEXT NOT NULL CHECK(selection_handling IN ('POSITIVE','NON_ZERO','NON_NAN')),
  settings_json TEXT NOT NULL CHECK(json_valid(settings_json)),
  scope_hash TEXT NOT NULL CHECK(length(trim(scope_hash))>0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,scope_hash),
  UNIQUE(owner,run_id,id)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_components (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  kind TEXT NOT NULL CHECK(kind IN ('SELECTION','COMBO')),
  expression TEXT NOT NULL CHECK(length(trim(expression))>0),
  canonical_expr TEXT NOT NULL CHECK(length(trim(canonical_expr))>0),
  canonical_hash TEXT NOT NULL CHECK(length(trim(canonical_hash))>0),
  own_only INTEGER NOT NULL CHECK(own_only IN (0,1)),
  component_count INTEGER CHECK(component_count IS NULL OR component_count>=0),
  usable INTEGER CHECK(usable IS NULL OR usable IN (0,1)),
  stat_members_json TEXT NOT NULL CHECK(json_valid(stat_members_json)),
  status TEXT NOT NULL CHECK(status IN ('STAGED','VALIDATED','REJECTED','QUARANTINED')),
  source_kind TEXT NOT NULL CHECK(source_kind IN ('MANUAL','TEMPLATE','IMPORTED','ADAPTIVE','LLM')),
  origin_ref TEXT,
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,kind,canonical_hash)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_pairs (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  scope_id TEXT NOT NULL CHECK(length(trim(scope_id))>0),
  selection_id TEXT NOT NULL CHECK(length(trim(selection_id))>0),
  combo_id TEXT NOT NULL CHECK(length(trim(combo_id))>0),
  pair_hash TEXT NOT NULL CHECK(length(trim(pair_hash))>0),
  state TEXT NOT NULL CHECK(state IN ('STAGED','EVALUATED','QUARANTINED','EXCLUDED')),
  reasons_json TEXT NOT NULL CHECK(json_valid(reasons_json)),
  added_at INTEGER NOT NULL CHECK(added_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id,scope_id) REFERENCES ms_run_scopes(owner,run_id,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,selection_id) REFERENCES ms_components(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,combo_id) REFERENCES ms_components(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,scope_id,pair_hash)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_evaluations (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  pair_id TEXT NOT NULL CHECK(length(trim(pair_id))>0),
  scope_id TEXT NOT NULL CHECK(length(trim(scope_id))>0),
  trial_key TEXT NOT NULL CHECK(length(trim(trial_key))>0),
  attempt_key TEXT NOT NULL CHECK(length(trim(attempt_key))>0),
  alpha_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('PASS','FAIL','PENDING','CONFLICT','ERROR','UNTESTED','UNSUPPORTED')),
  metrics_json TEXT NOT NULL CHECK(json_valid(metrics_json)),
  checks_json TEXT NOT NULL CHECK(json_valid(checks_json)),
  reasons_json TEXT NOT NULL CHECK(json_valid(reasons_json)),
  observed_at INTEGER NOT NULL CHECK(observed_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,pair_id) REFERENCES ms_pairs(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,run_id,scope_id) REFERENCES ms_run_scopes(owner,run_id,id) ON DELETE RESTRICT,
  UNIQUE(owner,pair_id,scope_id,trial_key,attempt_key)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_map_cells (
    owner TEXT NOT NULL, id TEXT NOT NULL, run_id TEXT NOT NULL, scope_id TEXT NOT NULL,
    cell_key TEXT NOT NULL, pair_id TEXT, score REAL, metrics_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL, PRIMARY KEY(owner,id), UNIQUE(owner,run_id,scope_id,cell_key),
    FOREIGN KEY(owner,run_id,scope_id) REFERENCES ms_run_scopes(owner,run_id,id),
    FOREIGN KEY(owner,pair_id) REFERENCES ms_pairs(owner,id)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_manifests (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  study_key TEXT NOT NULL CHECK(length(trim(study_key))>0),
  digest TEXT NOT NULL CHECK(length(trim(digest))>0),
  as_of TEXT NOT NULL CHECK(length(trim(as_of))>0),
  member_count INTEGER NOT NULL CHECK(member_count>=10),
  effective_groups REAL NOT NULL CHECK(effective_groups>=0),
  largest_group TEXT NOT NULL CHECK(length(trim(largest_group))>0),
  largest_share REAL NOT NULL CHECK(largest_share>=0 AND largest_share<=1),
  baseline_flag INTEGER NOT NULL CHECK(baseline_flag IN (0,1)),
  manifest_json TEXT NOT NULL CHECK(json_valid(manifest_json)),
  diff_json TEXT NOT NULL CHECK(json_valid(diff_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,study_key,digest)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_rounds (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  round_no INTEGER NOT NULL CHECK(round_no>=1),
  config_version INTEGER NOT NULL CHECK(config_version>=1),
  quote_id TEXT NOT NULL CHECK(length(trim(quote_id))>0),
  state TEXT NOT NULL CHECK(state IN ('OPEN','DRAINING','CLOSED','FAILED')),
  summary_json TEXT NOT NULL CHECK(json_valid(summary_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  closed_at INTEGER,
  PRIMARY KEY(owner,id),
  UNIQUE(owner,run_id,round_no),
  UNIQUE(owner,run_id,id),
  UNIQUE(owner,quote_id),
  CHECK((state IN ('CLOSED','FAILED'))=(closed_at IS NOT NULL)),
  CHECK(closed_at IS NULL OR closed_at>=created_at)
) STRICT;

CREATE TABLE IF NOT EXISTS ms_transitions (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  request_id TEXT NOT NULL CHECK(length(trim(request_id))>0),
  request_hash TEXT NOT NULL CHECK(length(trim(request_hash))>0),
  actor TEXT NOT NULL CHECK(length(trim(actor))>0),
  event TEXT NOT NULL CHECK(length(trim(event))>0),
  revision INTEGER NOT NULL CHECK(revision>=0),
  detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
  response_json TEXT NOT NULL CHECK(json_valid(response_json)),
  created_at INTEGER NOT NULL CHECK(created_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,request_id),
  UNIQUE(owner,run_id,revision)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ms_evidence (
  owner TEXT NOT NULL CHECK(length(trim(owner))>0),
  id TEXT NOT NULL CHECK(length(trim(id))>0),
  run_id TEXT NOT NULL CHECK(length(trim(run_id))>0),
  evaluation_id TEXT,
  receipt_id TEXT,
  kind TEXT NOT NULL CHECK(length(trim(kind))>0),
  digest TEXT NOT NULL CHECK(length(trim(digest))>0),
  payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
  recorded_at INTEGER NOT NULL CHECK(recorded_at>=0),
  PRIMARY KEY(owner,id),
  FOREIGN KEY(owner,run_id) REFERENCES ms_runs(owner,id) ON DELETE RESTRICT,
  FOREIGN KEY(owner,evaluation_id) REFERENCES ms_evaluations(owner,id) ON DELETE RESTRICT,
  UNIQUE(owner,run_id,kind,digest)
) STRICT;

CREATE TABLE IF NOT EXISTS submission_classifications (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  alpha_id TEXT NOT NULL,
  region TEXT NOT NULL,
  delay INTEGER NOT NULL,
  os_pool_snapshot_id TEXT,
  evidence_hash TEXT NOT NULL,
  evaluated_at DATETIME NOT NULL,
  created_at DATETIME NOT NULL,
  language TEXT NOT NULL,
  expression_hash TEXT,
  operator_count_source TEXT NOT NULL,
  operators_pp INTEGER,
  n_fields INTEGER,
  expression_budget_json TEXT NOT NULL,
  free_operators_json TEXT NOT NULL,
  excluded_grouping_fields_json TEXT NOT NULL,
  fields_json TEXT NOT NULL,
  datasets_json TEXT NOT NULL,
  single_dataset BOOLEAN,
  combined_label TEXT NOT NULL,
  track_results_json TEXT NOT NULL,
  native_checks_json TEXT NOT NULL,
  local_corr_json TEXT NOT NULL,
  ac10_submit_locked BOOLEAN NOT NULL,
  regular_blockers_json TEXT NOT NULL,
  pp_blockers_json TEXT NOT NULL,
  atom_blockers_json TEXT NOT NULL,
  pp_themes_matched_json TEXT NOT NULL,
  description_missing BOOLEAN NOT NULL,
  description_check_json TEXT NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(trim(alpha_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (typeof(delay) = 'integer' AND delay >= 0),
  CHECK (length(evidence_hash) = 64 AND evidence_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (length(trim(language)) > 0),
  CHECK (expression_hash IS NULL OR (length(expression_hash) = 64 AND expression_hash NOT GLOB '*[^0-9a-f]*')),
  CHECK (operator_count_source IN ('BRAIN_GROSS', 'BRAIN_PP_NET', 'LOCAL', 'UNKNOWN')),
  CHECK (operators_pp IS NULL OR (typeof(operators_pp) = 'integer' AND operators_pp >= 0)),
  CHECK (n_fields IS NULL OR (typeof(n_fields) = 'integer' AND n_fields >= 0)),
  CHECK (CASE WHEN json_valid(expression_budget_json) THEN json_type(expression_budget_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(free_operators_json) THEN json_type(free_operators_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(excluded_grouping_fields_json) THEN json_type(excluded_grouping_fields_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(fields_json) THEN json_type(fields_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(datasets_json) THEN json_type(datasets_json) = 'object' ELSE 0 END),
  CHECK (single_dataset IS NULL OR (typeof(single_dataset) = 'integer' AND single_dataset IN (0, 1))),
  CHECK (combined_label IN ('PP+ATOM+REGULAR', 'PP+REGULAR', 'PP+ATOM', 'PURE_PP', 'ATOM+REGULAR', 'ATOM', 'REGULAR', 'NONE')),
  CHECK (CASE WHEN json_valid(track_results_json) THEN json_type(track_results_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(native_checks_json) THEN json_type(native_checks_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(local_corr_json) THEN json_type(local_corr_json) = 'object' ELSE 0 END),
  CHECK (typeof(ac10_submit_locked) = 'integer' AND ac10_submit_locked IN (0, 1)),
  CHECK (CASE WHEN json_valid(regular_blockers_json) THEN json_type(regular_blockers_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(pp_blockers_json) THEN json_type(pp_blockers_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(atom_blockers_json) THEN json_type(atom_blockers_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(pp_themes_matched_json) THEN json_type(pp_themes_matched_json) = 'array' ELSE 0 END),
  CHECK (typeof(description_missing) = 'integer' AND description_missing IN (0, 1)),
  CHECK (CASE WHEN json_valid(description_check_json) THEN json_type(description_check_json) = 'object' ELSE 0 END),
  CONSTRAINT uq_submission_classification_account_id UNIQUE (account_id, id),
  CONSTRAINT uq_submission_classification_alpha_id UNIQUE (account_id, region, delay, alpha_id, id),
  CONSTRAINT uq_submission_classification_evidence UNIQUE (account_id, region, delay, alpha_id, evidence_hash),
  CONSTRAINT fk_submission_classification_os_scope FOREIGN KEY(account_id, region, os_pool_snapshot_id) REFERENCES submission_os_pool_snapshots (account_id, region, id) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS submission_staging_items (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  classification_id TEXT NOT NULL,
  alpha_id TEXT NOT NULL,
  region TEXT NOT NULL,
  delay INTEGER NOT NULL,
  track TEXT NOT NULL,
  status TEXT NOT NULL,
  pyramid TEXT,
  pyramid_multiplier REAL,
  metrics_json TEXT NOT NULL,
  native_checks_json TEXT NOT NULL,
  local_corr_json TEXT NOT NULL,
  mutual_corr_json TEXT NOT NULL,
  diversity_override BOOLEAN DEFAULT 0 NOT NULL,
  diversity_override_reason TEXT,
  priority_order INTEGER NOT NULL,
  revision INTEGER DEFAULT 1 NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  staged_at DATETIME NOT NULL,
  removed_at DATETIME,
  submitted_at DATETIME,
  PRIMARY KEY (id),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(trim(alpha_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (typeof(delay) = 'integer' AND delay >= 0),
  CHECK (track IN ('REGULAR', 'POWER_POOL', 'ATOM')),
  CHECK (status IN ('STAGED', 'SUBMITTED', 'REMOVED')),
  CHECK (pyramid IS NULL OR pyramid IN ('pv', 'risk', 'earnings', 'other', 'option', 'model', 'fundamental', 'institutions', 'analyst', 'shortinterest', 'insiders', 'socialmedia', 'news', 'sentiment', 'macro', 'imbalance', 'broker')),
  CHECK (pyramid_multiplier IS NULL OR (typeof(pyramid_multiplier) IN ('integer', 'real') AND pyramid_multiplier >= 0 AND pyramid_multiplier <= 1.7976931348623157e308)),
  CHECK (CASE WHEN json_valid(metrics_json) THEN json_type(metrics_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(native_checks_json) THEN json_type(native_checks_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(local_corr_json) THEN json_type(local_corr_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(mutual_corr_json) THEN json_type(mutual_corr_json) = 'object' ELSE 0 END),
  CHECK (typeof(diversity_override) = 'integer' AND diversity_override IN (0, 1)),
  CHECK (typeof(priority_order) = 'integer' AND priority_order >= 0),
  CHECK (typeof(revision) = 'integer' AND revision >= 1),
  CONSTRAINT ck_submission_staging_override CHECK ( (diversity_override = 0 AND diversity_override_reason IS NULL) OR (diversity_override = 1 AND diversity_override_reason IS NOT NULL AND length(trim(diversity_override_reason)) > 0)),
  CONSTRAINT ck_submission_staging_status_dates CHECK ( (status = 'STAGED' AND removed_at IS NULL AND submitted_at IS NULL) OR (status = 'REMOVED' AND removed_at IS NOT NULL AND submitted_at IS NULL) OR (status = 'SUBMITTED' AND submitted_at IS NOT NULL AND removed_at IS NULL)),
  CONSTRAINT uq_submission_staging_account_alpha UNIQUE (account_id, alpha_id),
  CONSTRAINT uq_submission_staging_account_id UNIQUE (account_id, id),
  CONSTRAINT uq_submission_staging_scope_alpha_id UNIQUE (account_id, region, alpha_id, id),
  CONSTRAINT fk_submission_staging_classification FOREIGN KEY(account_id, region, delay, alpha_id, classification_id) REFERENCES submission_classifications (account_id, region, delay, alpha_id, id) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS submission_review_batches (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  os_pool_snapshot_id TEXT,
  pool_hash TEXT NOT NULL,
  batch_hash TEXT NOT NULL,
  expected_pool_hash TEXT NOT NULL,
  daily_submit_cap INTEGER,
  brain_day DATE,
  quota_json TEXT NOT NULL,
  selected_alpha_ids_json TEXT NOT NULL,
  selection_json TEXT NOT NULL,
  seal_basis_json TEXT NOT NULL,
  projected_impact_json TEXT NOT NULL,
  pyramid_after_json TEXT NOT NULL,
  blockers_json TEXT NOT NULL,
  preflight_json TEXT NOT NULL,
  status TEXT NOT NULL,
  created_by TEXT NOT NULL,
  confirmation_id TEXT,
  confirmed_by TEXT,
  confirmed_at DATETIME,
  sealed_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  finished_at DATETIME,
  PRIMARY KEY (id),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (length(pool_hash) = 64 AND pool_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (length(batch_hash) = 64 AND batch_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (length(expected_pool_hash) = 64 AND expected_pool_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (daily_submit_cap IS NULL OR (typeof(daily_submit_cap) = 'integer' AND daily_submit_cap >= 0)),
  CHECK (CASE WHEN json_valid(quota_json) THEN json_type(quota_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(selected_alpha_ids_json) THEN json_type(selected_alpha_ids_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(selection_json) THEN json_type(selection_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(seal_basis_json) THEN json_type(seal_basis_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(projected_impact_json) THEN json_type(projected_impact_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(pyramid_after_json) THEN json_type(pyramid_after_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(blockers_json) THEN json_type(blockers_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(preflight_json) THEN json_type(preflight_json) = 'object' ELSE 0 END),
  CHECK (status IN ('SEALED', 'BLOCKED', 'QUEUED', 'RUNNING', 'VERIFYING', 'SUBMITTED', 'PARTIAL_SUBMITTED', 'NEEDS_RECONCILE', 'ABORTED')),
  CHECK (length(trim(created_by)) > 0),
  CHECK (confirmation_id IS NULL OR length(trim(confirmation_id)) > 0),
  CHECK (confirmed_by IS NULL OR length(trim(confirmed_by)) > 0),
  CONSTRAINT ck_submission_review_confirmation CHECK ( (confirmation_id IS NULL AND confirmed_by IS NULL AND confirmed_at IS NULL) OR (confirmation_id IS NOT NULL AND confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL)),
  CONSTRAINT ck_submission_review_dispatch CHECK ( status NOT IN ('QUEUED', 'RUNNING', 'VERIFYING', 'SUBMITTED', 'PARTIAL_SUBMITTED', 'NEEDS_RECONCILE') OR (confirmation_id IS NOT NULL AND daily_submit_cap IS NOT NULL AND daily_submit_cap > 0 AND brain_day IS NOT NULL)),
  CONSTRAINT ck_submission_review_sealed_unconfirmed CHECK (status <> 'SEALED' OR confirmation_id IS NULL),
  CONSTRAINT ck_submission_review_finished CHECK ( (status IN ('BLOCKED', 'SUBMITTED', 'PARTIAL_SUBMITTED', 'ABORTED') AND finished_at IS NOT NULL) OR (status IN ('SEALED', 'QUEUED', 'RUNNING', 'VERIFYING', 'NEEDS_RECONCILE') AND finished_at IS NULL)),
  CONSTRAINT uq_submission_review_account_id UNIQUE (account_id, id),
  CONSTRAINT uq_submission_review_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT uq_submission_review_confirmation UNIQUE (account_id, confirmation_id),
  CONSTRAINT fk_submission_review_os_scope FOREIGN KEY(account_id, region, os_pool_snapshot_id) REFERENCES submission_os_pool_snapshots (account_id, region, id) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS submission_os_pool_snapshots (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  as_of DATETIME NOT NULL,
  created_at DATETIME NOT NULL,
  ttl_hours INTEGER DEFAULT 24 NOT NULL,
  source TEXT NOT NULL,
  status TEXT NOT NULL,
  snapshot_hash TEXT NOT NULL,
  alphas_json TEXT NOT NULL,
  pnl_json TEXT NOT NULL,
  coverage_json TEXT NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (typeof(ttl_hours) = 'integer' AND ttl_hours > 0),
  CHECK (source IN ('LIVE', 'IMPORT')),
  CHECK (status IN ('COMPLETE', 'PARTIAL')),
  CHECK (length(snapshot_hash) = 64 AND snapshot_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (CASE WHEN json_valid(alphas_json) THEN json_type(alphas_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(pnl_json) THEN json_type(pnl_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(coverage_json) THEN json_type(coverage_json) = 'object' ELSE 0 END),
  CONSTRAINT uq_submission_os_pool_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT uq_submission_os_pool_scope_hash UNIQUE (account_id, region, snapshot_hash)
);

CREATE TABLE IF NOT EXISTS submission_audit_events (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT,
  alpha_id TEXT,
  occurred_at DATETIME NOT NULL,
  actor_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  status TEXT NOT NULL,
  reason TEXT,
  evidence_json TEXT NOT NULL,
  os_pool_snapshot_id TEXT,
  classification_id TEXT,
  staging_item_id TEXT,
  batch_id TEXT,
  receipt_id TEXT,
  genius_snapshot_id TEXT,
  PRIMARY KEY (id),
  CHECK (length(trim(account_id)) > 0),
  CHECK (region IS NULL OR (length(region) > 0 AND region = upper(region))),
  CHECK (alpha_id IS NULL OR length(trim(alpha_id)) > 0),
  CHECK (length(trim(actor_id)) > 0),
  CHECK (event_type IN ('STAGING_ADD', 'STAGING_REMOVE', 'DIVERSITY_OVERRIDE', 'CLASSIFICATION', 'OS_POOL_SYNC', 'GENIUS_SNAPSHOT', 'REVIEW_PREVIEW', 'REVIEW_CONFIRM', 'SUBMISSION_RECEIPT')),
  CHECK (status IN ('OK', 'PARTIAL', 'BLOCKED', 'PENDING', 'FAILED', 'AMBIGUOUS')),
  CHECK (CASE WHEN json_valid(evidence_json) THEN json_type(evidence_json) = 'object' ELSE 0 END),
  CONSTRAINT ck_submission_audit_os_scope CHECK (os_pool_snapshot_id IS NULL OR region IS NOT NULL),
  CONSTRAINT fk_submission_audit_os_scope FOREIGN KEY(account_id, region, os_pool_snapshot_id) REFERENCES submission_os_pool_snapshots (account_id, region, id) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_submission_audit_classification FOREIGN KEY(account_id, classification_id) REFERENCES submission_classifications (account_id, id) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_submission_audit_staging FOREIGN KEY(account_id, staging_item_id) REFERENCES submission_staging_items (account_id, id) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_submission_audit_batch FOREIGN KEY(account_id, batch_id) REFERENCES submission_review_batches (account_id, id) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS quality_guard_policies (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  strict_self_ratio BOOLEAN DEFAULT 0 NOT NULL,
  dedup_similarity_threshold REAL DEFAULT (0.85) NOT NULL,
  dead_core_ttl_hours INTEGER DEFAULT 48 NOT NULL,
  dead_core_exhaustion_threshold INTEGER DEFAULT 12 NOT NULL,
  radar_sharpe_threshold REAL DEFAULT (1.0) NOT NULL,
  revision INTEGER DEFAULT 1 NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(id)) > 0),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (typeof(strict_self_ratio) = 'integer' AND strict_self_ratio IN (0, 1)),
  CHECK (typeof(dedup_similarity_threshold) IN ('integer', 'real') AND dedup_similarity_threshold BETWEEN 0 AND 1),
  CHECK (typeof(dead_core_ttl_hours) = 'integer' AND dead_core_ttl_hours >= 1),
  CHECK (typeof(dead_core_exhaustion_threshold) = 'integer' AND dead_core_exhaustion_threshold >= 1),
  CHECK (typeof(radar_sharpe_threshold) IN ('integer', 'real') AND abs(radar_sharpe_threshold) <= 1.7976931348623157e308),
  CHECK (typeof(revision) = 'integer' AND revision >= 1),
  CONSTRAINT uq_quality_policy_scope UNIQUE (account_id, region)
);

CREATE TABLE IF NOT EXISTS quality_dead_cores (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  core_hash TEXT NOT NULL,
  core_preview TEXT NOT NULL,
  status TEXT NOT NULL,
  attempt_count INTEGER DEFAULT 0 NOT NULL,
  reason TEXT NOT NULL,
  source TEXT NOT NULL,
  activated_at DATETIME,
  expires_at DATETIME,
  ended_at DATETIME,
  revision INTEGER DEFAULT 1 NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(id)) > 0),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (length(core_hash) = 64 AND core_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (length(trim(core_preview)) > 0),
  CHECK (status IN ('ACTIVE', 'RELEASED', 'EXPIRED')),
  CHECK (typeof(attempt_count) = 'integer' AND attempt_count >= 0),
  CHECK (length(trim(reason)) > 0),
  CHECK (length(trim(source)) > 0),
  CHECK (typeof(revision) = 'integer' AND revision >= 1),
  CHECK ((status = 'ACTIVE' AND activated_at IS NOT NULL AND expires_at > activated_at AND expires_at IS NOT NULL AND ended_at IS NULL) OR (status IN ('RELEASED', 'EXPIRED') AND ((activated_at IS NULL AND expires_at IS NULL AND ended_at IS NULL AND status = 'RELEASED') OR (activated_at IS NOT NULL AND expires_at IS NOT NULL AND expires_at > activated_at AND ended_at IS NOT NULL)))),
  CONSTRAINT uq_quality_dead_core_key UNIQUE (account_id, region, core_hash),
  CONSTRAINT uq_quality_dead_core_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT fk_quality_dead_core_policy FOREIGN KEY(account_id, region) REFERENCES quality_guard_policies (account_id, region) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS quality_field_blacklist (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  field_name TEXT NOT NULL,
  scope TEXT NOT NULL,
  session_generation TEXT,
  status TEXT NOT NULL,
  reason_code TEXT NOT NULL,
  reason TEXT NOT NULL,
  source TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  blocked_at DATETIME NOT NULL,
  expires_at DATETIME,
  released_at DATETIME,
  override_from DATETIME,
  override_until DATETIME,
  override_reason TEXT,
  override_source TEXT,
  revision INTEGER DEFAULT 1 NOT NULL,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(id)) > 0),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (length(trim(field_name)) > 0),
  CHECK (scope IN ('SESSION', 'PERSISTENT')),
  CHECK (session_generation IS NULL OR length(trim(session_generation)) > 0),
  CHECK (status IN ('ACTIVE', 'RELEASED')),
  CHECK (reason_code IN ('MISSING_DATA', 'LOW_COVERAGE', 'INACCESSIBLE', 'REPEATED_FIELD_FAILURE')),
  CHECK (length(trim(reason)) > 0),
  CHECK (length(trim(source)) > 0),
  CHECK (CASE WHEN json_valid(evidence_json) THEN json_type(evidence_json) = 'object' ELSE 0 END),
  CHECK (typeof(revision) = 'integer' AND revision >= 1),
  CHECK ((scope = 'SESSION' AND session_generation IS NOT NULL) OR (scope = 'PERSISTENT' AND session_generation IS NULL)),
  CHECK (expires_at IS NULL OR expires_at > blocked_at),
  CHECK ((status = 'ACTIVE' AND released_at IS NULL) OR (status = 'RELEASED' AND released_at IS NOT NULL)),
  CHECK ((override_from IS NULL AND override_until IS NULL AND override_reason IS NULL AND override_source IS NULL) OR (status = 'ACTIVE' AND override_from IS NOT NULL AND override_until IS NOT NULL AND override_until > override_from AND override_reason IS NOT NULL AND length(trim(override_reason)) > 0 AND override_source IS NOT NULL AND length(trim(override_source)) > 0)),
  CONSTRAINT uq_quality_field_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT fk_quality_field_policy FOREIGN KEY(account_id, region) REFERENCES quality_guard_policies (account_id, region) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS quality_radar_snapshots (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  direction_key TEXT NOT NULL,
  direction_kind TEXT NOT NULL,
  request_id TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  as_of DATETIME NOT NULL,
  created_at DATETIME NOT NULL,
  signal TEXT NOT NULL,
  dsi REAL,
  input_json TEXT NOT NULL,
  metrics_json TEXT NOT NULL,
  guards_json TEXT NOT NULL,
  comparison_json TEXT NOT NULL,
  PRIMARY KEY (id),
  CHECK (length(trim(id)) > 0),
  CHECK (length(trim(account_id)) > 0),
  CHECK (length(region) > 0 AND region = upper(region)),
  CHECK (length(trim(direction_key)) > 0),
  CHECK (direction_kind IN ('BATCH', 'CAMPAIGN', 'DATASET', 'ALPHA_FAMILY')),
  CHECK (length(trim(request_id)) > 0),
  CHECK (length(request_hash) = 64 AND request_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (length(input_hash) = 64 AND input_hash NOT GLOB '*[^0-9a-f]*'),
  CHECK (signal IN ('GREEN', 'YELLOW', 'RED', 'DEAD')),
  CHECK (dsi IS NULL OR (typeof(dsi) IN ('integer', 'real') AND dsi BETWEEN 0 AND 1)),
  CHECK (CASE WHEN json_valid(input_json) THEN json_type(input_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(metrics_json) THEN json_type(metrics_json) = 'object' ELSE 0 END),
  CHECK (CASE WHEN json_valid(guards_json) THEN json_type(guards_json) = 'array' ELSE 0 END),
  CHECK (CASE WHEN json_valid(comparison_json) THEN json_type(comparison_json) = 'object' ELSE 0 END),
  CHECK (dsi IS NOT NULL OR signal = 'YELLOW'),
  CONSTRAINT uq_quality_radar_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT uq_quality_radar_request UNIQUE (account_id, request_id),
  CONSTRAINT fk_quality_radar_policy FOREIGN KEY(account_id, region) REFERENCES quality_guard_policies (account_id, region) ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS ops_correlation_queue (
  enqueue_seq INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  created_at DATETIME NOT NULL,
  alpha_id TEXT NOT NULL,
  check_kind TEXT NOT NULL,
  priority INTEGER DEFAULT 1 NOT NULL,
  revision INTEGER DEFAULT 1 NOT NULL,
  updated_at DATETIME NOT NULL,
  status TEXT NOT NULL,
  holds_slot BOOLEAN DEFAULT 0 NOT NULL,
  job_id TEXT,
  retry_not_before DATETIME,
  closed_at DATETIME,
  subject_json TEXT NOT NULL,
  settlement_json TEXT,
  CONSTRAINT ck_ops_correlation_queue_enqueue_seq CHECK (enqueue_seq > 0),
  CONSTRAINT ck_ops_correlation_queue_id CHECK (typeof(id) = 'text' AND length(trim(id)) > 0),
  CONSTRAINT ck_ops_correlation_queue_alpha_id CHECK (typeof(alpha_id) = 'text' AND length(trim(alpha_id)) > 0),
  CONSTRAINT ck_ops_correlation_queue_account_id CHECK (typeof(account_id) = 'text' AND length(trim(account_id)) > 0 AND account_id <> '@UNVERIFIED'),
  CONSTRAINT ck_ops_correlation_queue_region CHECK (typeof(region) = 'text' AND length(trim(region)) > 0 AND region = upper(region) AND region NOT GLOB '*[^A-Z0-9_]*'),
  CONSTRAINT ck_ops_correlation_queue_created_at CHECK (typeof(created_at) = 'text' AND length(created_at) = 26 AND created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_correlation_queue_updated_at CHECK (typeof(updated_at) = 'text' AND length(updated_at) = 26 AND updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_correlation_queue_check_kind CHECK (check_kind IN ('PRODUCTION', 'SELF', 'PP')),
  CONSTRAINT ck_ops_correlation_queue_priority CHECK (typeof(priority) = 'integer' AND priority >= 0 AND priority <= 2),
  CONSTRAINT ck_ops_correlation_queue_revision CHECK (typeof(revision) = 'integer' AND revision >= 1),
  CONSTRAINT ck_ops_correlation_queue_status CHECK (status IN ('QUEUED', 'RESERVED', 'PROCESSING', 'RECONCILE_REQUIRED', 'COMPLETED', 'FAILED', 'CANCELLED')),
  CONSTRAINT ck_ops_correlation_queue_holds_slot CHECK (typeof(holds_slot) = 'integer' AND holds_slot IN (0, 1)),
  CONSTRAINT ck_ops_correlation_queue_job_id CHECK (job_id IS NULL OR (typeof(job_id) = 'text' AND length(trim(job_id)) > 0)),
  CONSTRAINT ck_ops_correlation_queue_retry_not_before CHECK (retry_not_before IS NULL OR (typeof(retry_not_before) = 'text' AND length(retry_not_before) = 26 AND retry_not_before GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]')),
  CONSTRAINT ck_ops_correlation_queue_closed_at CHECK (closed_at IS NULL OR (typeof(closed_at) = 'text' AND length(closed_at) = 26 AND closed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]')),
  CONSTRAINT ck_ops_correlation_queue_subject_json CHECK (CASE WHEN json_valid(subject_json) THEN json_type(subject_json) = 'object' ELSE 0 END),
  CONSTRAINT ck_ops_correlation_queue_settlement_json CHECK (settlement_json IS NULL OR (CASE WHEN json_valid(settlement_json) THEN json_type(settlement_json) = 'object' ELSE 0 END)),
  CONSTRAINT ck_ops_correlation_queue_time_order CHECK (updated_at >= created_at),
  CONSTRAINT ck_ops_correlation_queue_slot CHECK (holds_slot = (status IN ('RESERVED', 'PROCESSING', 'RECONCILE_REQUIRED')) AND (holds_slot = 0 OR job_id IS NOT NULL)),
  CONSTRAINT ck_ops_correlation_queue_terminal CHECK ((closed_at IS NOT NULL) = (status IN ('COMPLETED', 'FAILED', 'CANCELLED')) AND (settlement_json IS NOT NULL) = (closed_at IS NOT NULL) AND (closed_at IS NULL OR closed_at >= created_at)),
  CONSTRAINT ck_ops_correlation_queue_retry_deadline CHECK (retry_not_before IS NULL OR retry_not_before >= created_at),
  CONSTRAINT uq_ops_correlation_queue_scope_id UNIQUE (account_id, region, id),
  CONSTRAINT uq_ops_correlation_queue_id UNIQUE (id)
);

CREATE TABLE IF NOT EXISTS ops_overfit_reports (
  id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  region TEXT NOT NULL,
  created_at DATETIME NOT NULL,
  campaign_ref TEXT NOT NULL,
  alpha_id TEXT,
  as_of DATETIME NOT NULL,
  period_from DATETIME NOT NULL,
  period_to DATETIME NOT NULL,
  policy_revision INTEGER NOT NULL,
  method_version TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  status TEXT NOT NULL,
  input_json TEXT NOT NULL,
  results_json TEXT NOT NULL,
  PRIMARY KEY (id),
  CONSTRAINT ck_ops_overfit_reports_id CHECK (typeof(id) = 'text' AND length(trim(id)) > 0),
  CONSTRAINT ck_ops_overfit_reports_campaign_ref CHECK (typeof(campaign_ref) = 'text' AND length(trim(campaign_ref)) > 0),
  CONSTRAINT ck_ops_overfit_reports_method_version CHECK (typeof(method_version) = 'text' AND length(trim(method_version)) > 0),
  CONSTRAINT ck_ops_overfit_reports_account_id CHECK (typeof(account_id) = 'text' AND length(trim(account_id)) > 0 AND account_id <> '@UNVERIFIED'),
  CONSTRAINT ck_ops_overfit_reports_region CHECK (typeof(region) = 'text' AND length(trim(region)) > 0 AND region = upper(region) AND region NOT GLOB '*[^A-Z0-9_]*'),
  CONSTRAINT ck_ops_overfit_reports_created_at CHECK (typeof(created_at) = 'text' AND length(created_at) = 26 AND created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_overfit_reports_as_of CHECK (typeof(as_of) = 'text' AND length(as_of) = 26 AND as_of GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_overfit_reports_period_from CHECK (typeof(period_from) = 'text' AND length(period_from) = 26 AND period_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_overfit_reports_period_to CHECK (typeof(period_to) = 'text' AND length(period_to) = 26 AND period_to GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]'),
  CONSTRAINT ck_ops_overfit_reports_alpha_id CHECK (alpha_id IS NULL OR (typeof(alpha_id) = 'text' AND length(trim(alpha_id)) > 0)),
  CONSTRAINT ck_ops_overfit_reports_policy_revision CHECK (typeof(policy_revision) = 'integer' AND policy_revision >= 0),
  CONSTRAINT ck_ops_overfit_reports_input_hash CHECK (length(input_hash) = 64 AND input_hash NOT GLOB '*[^0-9a-f]*'),
  CONSTRAINT ck_ops_overfit_reports_status CHECK (status IN ('COMPLETE', 'INCOMPLETE')),
  CONSTRAINT ck_ops_overfit_reports_input_json CHECK (CASE WHEN json_valid(input_json) THEN json_type(input_json) = 'object' ELSE 0 END),
  CONSTRAINT ck_ops_overfit_reports_results_json CHECK (CASE WHEN json_valid(results_json) THEN json_type(results_json) = 'object' ELSE 0 END),
  CONSTRAINT ck_ops_overfit_reports_period CHECK (period_from < period_to AND period_to <= as_of),
  CONSTRAINT uq_ops_overfit_reports_scope_id UNIQUE (account_id, region, id)
);

CREATE INDEX IF NOT EXISTS sim_owner_gate ON sim_results(alpha_owner, passed_gate, region, delay);
CREATE INDEX IF NOT EXISTS sim_alpha ON sim_results(alpha_id);
CREATE INDEX IF NOT EXISTS fields_context
    ON catalog_field_availability(instrument, region, delay, universe, field_id);
CREATE INDEX IF NOT EXISTS datasets_context
    ON catalog_dataset_availability(instrument, region, delay, universe, dataset_id);
CREATE INDEX IF NOT EXISTS fields_dataset ON catalog_field_concepts(dataset_id);
"""
TABLES = tuple(re.findall(r"^CREATE TABLE IF NOT EXISTS (\w+)", _SCHEMA, re.MULTILINE))


class QuantDB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size:
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as src:
                pending = needs_migration(src)
            if pending:
                migrate_alpha_db(self.path)
        with self.connect() as conn:
            conn.executescript(_SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            apply_schema(conn)
            if not conn.execute("SELECT 1 FROM operator_ref LIMIT 1").fetchone():
                conn.executemany(
                    "INSERT INTO operator_ref(name,scope,signature,params_json,updated_at) "
                    "VALUES (?, 'REGULAR', ?, ?, ?)",
                    (
                        (name, f"{name}({params})", json.dumps(params.split(", ")), time.time())
                        for name, params in SIGNATURES.items()
                    ),
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Share one write transaction with nested services on this worker thread."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._local.connection = conn
            try:
                yield conn
            finally:
                del self._local.connection

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if (current := getattr(self._local, "connection", None)) is not None:
            yield current
            return
        conn = sqlite3.connect(self.path, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()
