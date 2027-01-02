export type { AgentControlMode, AgentControlState, WebViewTabInfo } from "../../../desktop/src/webviews";
export const effortTiers = ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"] as const;
export type EffortTier = typeof effortTiers[number];
export type ProviderInfo = {
  id: string; kind: "acp" | "direct_api"; label: string;
  provider_type: "openai_compat" | "anthropic" | "gemini" | "ollama" | null;
  base_url: string | null; api_key_env: string | null; env_set: boolean;
  default_model: string | null; models: string[]; available: boolean; reason: string | null;
};
export type ModelCatalogEntry = {
  id: string; name: string; family: string; effort: string | null; description: string | null;
};
export type ProviderCatalog = {
  source: "live" | "cached" | "static" | "unavailable"; discovered_at: string;
  models: ModelCatalogEntry[]; error: string | null;
};
export type ApiError = { error: { code: string; message: string; hint?: string | null }; trace_id?: string };
export type Health = { ok: boolean; db_ready: boolean; version: string; ace_lab_home: string; katyusha_status: string; last_project_id?: string | null };
export type Routing = {
  tasks: Record<string, { agent: string; model: string; effort: string }>;
  roles: Record<string, string>;
};
export type Status = {
  python_version: string; git_available: boolean;
  adapters: Record<string, { available: boolean; reason: string | null }>;
  routing: Routing;
};
export type Project = {
  id: string; name: string; workspace_path: string; research_type: "general" | "alpha" | "market" | "workflow";
  created_at: string; updated_at: string; directories?: Record<string, number>;
};
export type Snapshot = { id: string; phase: "before" | "after" | "manual" | "pre_rollback"; commit_sha: string; created_at: string };
export type ExportResult = { archive_path: string; excluded_files: string[]; scrubbed_patterns_count: number };
export type Note = { slug: string; path: string };
export type WatchRun = { status: "ok" | "timeout" | "error"; ran_at: string; error_message: string | null };
export type Watch = { id: string; title: string; schedule: string; paused: boolean; latest_state: WatchRun | null };
export type Block = {
  id?: string; kind: "figure" | "bars" | "table" | "note" | "embed" | "suggest";
  width?: number; title?: string; error?: string; data?: unknown; hint?: string; path?: string;
};
export type Dashboard = { slug: string; title?: string; description?: string; blocks: Block[]; error?: string };
export type ResearchItem = {
  id: string; title: string; body: string; kind: string; verdict: "pass" | "fail" | "inconclusive" | null;
};
export const gates = ["data_integrity", "hypothesis_register", "causality_check", "overfit_check"] as const;
export type GateRun = {
  id: string; research_item_id: string; gate_name: typeof gates[number]; checks_json: string;
  passed: 0 | 1; summary: string; ran_at: string;
};
export type Check = { name: string; ok: boolean; value: unknown; threshold: unknown; note: string };
export type Bridge = { status: "online" | "offline" | "contract_error"; url: string; latency_ms?: number; detail?: string | null };
export type BridgeSessionSummary = {
  ok: boolean; state: string; remaining: number; remaining_human: string; renew_required: boolean;
  user_id: string | null; display_name: string | null;
};
export type BridgeCapabilities = {
  memetic_enabled: boolean; evolution_live_enabled: boolean; adaptive_search_enabled: boolean;
  campaign_live_enabled: boolean; campaign_admission_enabled: boolean; telegram_enabled: boolean;
  campaign_service_configured: boolean; active_jobs: number; version: string;
};
export type BridgeOverview = Bridge & {
  latency_ms: number; version: string | null; session: BridgeSessionSummary | null;
  capabilities: BridgeCapabilities | null; brain_calls: 0; detail: string | null;
};
export type PendingWriteReceipt = { pending_id: string } & (
  | { status: "staged" | "undone"; payload: { action?: "stage_draft"; region?: string; params?: object } }
  | { status: "dispatched" | "undone"; action: "katyusha_queue_enqueue" | "katyusha_osmosis_preview";
      region: string; request_id: string; response: Record<string, unknown> }
);
export type BridgeFeedback = { pending_id: string; code: "bridge_policy_denied" } | PendingWriteReceipt;
type Identity = { id: string; name: string; description: string };
export const skillCategories = [
  "research", "alpha-design", "data", "simulation", "search", "governance",
  "workbench", "orchestration", "journal",
] as const;
export type SkillCategory = typeof skillCategories[number];
export type Skill = Identity & {
  category: SkillCategory; version: string; playbook_path: string;
  tags: string[]; references: string[];
};
export type SkillReferenceInfo = { path: string; title: string; bytes: number };
export type SkillDetail = Omit<Skill, "references"> & {
  references: SkillReferenceInfo[]; skill_md: string; playbook_md: string;
};
export type ProjectSkill = Skill & { enabled: boolean };
export type ProjectSkills = { enabled_extensions: string[]; skills: ProjectSkill[] };
export type SkillSyncResult = { synced: string[] };
export type SkillComponent = { path: string; content: string };
export type Thread = {
  model_id?: string | null; effort?: EffortTier | null;
  id: string; title: string; agent_id: string; persona_id?: string | null; parent_thread_id: string | null;
  access: "read" | "read_write"; status: "running" | "ready" | "stopped" | "error"; last_error: string | null;
};
export type Message = {
  id: number; role: "user" | "assistant" | "system" | "tool"; kind: string; content: string; created_at: string;
};
export type Permission = { id: number; tool_name: string; decision: "allow" | "deny"; policy_source: string; created_at: string };
export type Telemetry = {
  tool_calls: { tool_name: string; outcome: string; duration_ms: number }[];
  turn_tokens: { input_tokens: number; output_tokens: number; cache_read_tokens: number; thought_tokens: number }[];
  permission_log: Permission[];
};
export type PendingWrite = {
  receipt?: PendingWriteReceipt;
  id: string; title: string; kind: string; author: string; payload_json: string;
  status: "pending" | "approved" | "rejected" | "undone";
};
export type View = {
  route: string; active_tab: string; selected_item_id: string | null; visible_dashboard: string | null;
  active_thread_id: string | null; active_rail: string;
};
export type StudioCommand = { action: "open_studio"; target: string; payload?: Record<string, never> };
export type Command = {
  command_id: string; status: "queued";
} & (StudioCommand | {
  action: "navigate" | "select_project" | "open_dashboard" | "open_webtab";
  target: string; payload?: Record<string, unknown>;
});
export type Ack = { command_id: string; status: "applied" | "rejected"; reason?: string };
export type Context = { view: View | null; cmd: Command | null; ack: Ack | null };
export type QuantRoute = "overview" | "data" | "alpha" | "master" | "super" | "simulate" | "autopilot" | "portfolio" | "workspace" | "webtabs" | "skills";
export type ResearchTrack = "REGULAR" | "POWER_POOL" | "ATOM";
export type DraftExpr = {
  id: string; expression: string; hypothesis?: string | null; created_at: string;
  source: "user" | "agent" | "template" | "rescue";
  validation_status?: "unvalidated" | "valid" | "invalid";
};
export type AccountScopeOption = {
  instrument?: string; region: string; delay: number; universes: string[]; neutralizations: string[];
};
export type DataOptionsResponse = { records: AccountScopeOption[]; source?: string };
export type StudioContext = {
  instrument: string; region: string; delay: number; universe: string; neutralization: string;
  decay: number; truncation: number; selected_datasets: string[]; selected_fields: string[];
  draft_expressions: DraftExpr[]; active_run_id?: string | null; active_alpha_id?: string | null;
  active_master_run_id?: string | null; active_super_run_id?: string | null;
  selected_candidate_ids?: string[];
  research_track?: ResearchTrack; active_strategy?: string;
};
export type ExecutiveRunSummary = {
  run_id: string; state: string; strategy_id: string; revision: number;
  track?: string; send_used: number; send_cap: number | null; preview_used?: number; preview_cap?: number | null;
  updated_at: number;
};
export type RankedAlphaVariant = {
  alpha_id: string; expression: string; h_score: number; grade: "S" | "A" | "B" | "C";
  readiness: "READY" | "NEEDS_CORR" | "CONFLICT";
  margin_bps: number | null; turnover: number | null; sharpe: number | null; fitness: number | null;
};
export type RankedAlpha = RankedAlphaVariant & {
  id: number; track: ResearchTrack | "SUPER"; region: string; delay: number;
  scores: Record<"margin" | "turnover" | "quality" | "parsimony" | "readiness", number>;
  readiness_reasons: string[]; operators_pp: number | null; n_ops: number | null;
  self_corr: number | null; prod_corr: number | null; powerpool_corr: number | null;
  pp_budget_ok: boolean; n_fields: number | null; issues: string[];
  single_dataset: boolean; atom_estimated: boolean;
  cluster_size: number; variants: RankedAlphaVariant[];
};
export type AlphaRecord = {
  alpha_id: string; formula: string | null; selection: string | null; combo: string | null;
  alpha_type: "REGULAR" | "SUPER"; status: "ACTIVE" | "SUBMITTED" | "UNSUBMITTED" | "UNKNOWN";
  freshness: "official" | "cached" | "stale"; region: string | null; universe: string | null;
  delay: number | null; sharpe: number | null; fitness: number | null; all_checks_pass: boolean;
  n_pass: number; n_fail: number; n_error: number; n_pending: number; n_warning: number;
};
export type AlphaPage = { items: AlphaRecord[]; total: number; limit: number; offset: number };

export type AlphaRankingsResponse = {
  available_regions?: string[];
  track: RankedAlpha["track"]; preset: string; presets: Record<string, RankedAlpha["scores"]>;
  track_counts: Record<string, number>; filtered_count: number; total_passing: number;
  items: RankedAlpha[]; brain_calls: 0; zero_auto_submit?: boolean;
};
export type ExecutiveTelemetry = {
  sim_totals: {
    total: number; regular_total: number; super_total: number;
    passed: number; regular_passed: number; super_passed: number; pass_rate: number;
  };
  by_region_delay: {
    region: string; delay: number; total: number; passed: number;
    pass_rate: number; best_sharpe: number | null; best_fitness: number | null;
  }[];
  ranked_top?: {
    POWER_POOL: RankedAlpha[]; REGULAR: RankedAlpha[]; SUPER: RankedAlpha[];
    counts?: Record<string, number>; preset?: string;
  };
  best_passing: {
    alpha_id: string; alpha_source: string; expression: string; region: string;
    delay: number; universe: string; sharpe: number | null; fitness: number | null;
    turnover: number | null; created_at: string | null;
  }[];
  funnel: Record<string, number>;
  quality: { dead_cores_active: number; blacklisted_fields_active: number };
  tracks: Record<string, { staged: number; classified: number }>;
  master_regular: {
    total_runs: number; active_runs: number; attention_runs: number;
    send_used: number; send_cap: number | null; runs: ExecutiveRunSummary[];
  };
  master_super: {
    total_runs: number; active_runs: number; attention_runs: number;
    send_used: number; send_cap: number | null; total_pairs: number; usable_selections: number;
    runs: ExecutiveRunSummary[];
  };
};
export type ProjectOverview = {
  project: {
    id: string; name: string; research_type: string; notes_count: number;
    watches_count: number; dashboards_count: number; staged_drafts_count: number;
    region?: string; delay?: number; universe?: string; research_track?: ResearchTrack;
    active_master_run_id?: string | null; active_super_run_id?: string | null;
  };
  skills: { total_catalog: number; enabled_count: number; synced_disk_count: number; sync_drift: boolean };
  governance: {
    permission_mode: string; pending_count: number; by_kind: Record<string, number>;
    items: { id: string; title: string; kind: string; author: string; action?: string | null; created_at: string }[];
  };
  threads: {
    total: number; running: number; error: number;
    recent: {
      id: string; title: string; agent_id: string; model_id?: string | null;
      status: string; input_tokens: number; output_tokens: number; updated_at: string;
    }[];
  };
  engine: {
    katyusha_status: string; latency_ms?: number | null; version?: string | null;
    session: BridgeSessionSummary | null; capabilities: BridgeCapabilities | null;
  };
  executive: ExecutiveTelemetry | null;
  attention_alerts: { code: string; severity: string; message: string; target: string }[];
  brain_calls: 0;
};
export type AutoApproveMode = "inherit" | "full_research" | "zero_spend" | "off";
export type AutoApprovePreset = "full_research" | "zero_spend" | "custom";
export type LocalBudgetDraft<T> = {
  [K in keyof T]: K extends "send_cap" | "preview_cap" ? T[K] | null : T[K]
} & { project_ref?: string };
export type AutoApproveRules = { local_writes: boolean; zero_spend_quant: boolean; paid_simulations: boolean };
export type SubmissionPolicy = {
  enabled: boolean; kill_switch: boolean; allow_bot_submit: boolean; daily_submit_cap: number | null;
  bot_submit_effective_enabled: boolean; bot_submit_global_locked: boolean; bot_submit_global_enabled: boolean;
  bot_submit_env_override: boolean | null;
};
export type SubmissionSelection = { alpha_id: string; track: string | null };
export type SubmissionBatch = {
  id: string; status: string; batch_hash: string; pool_hash: string; daily_submit_cap: number;
  selection?: SubmissionSelection[]; selected_alpha_ids?: string[];
};
export type AutoApprovePolicy = SubmissionPolicy & {
  preset: AutoApprovePreset; rules: AutoApproveRules;
  max_sims_per_approval: number | null; max_daily_auto_sims: number | null; updated_at: string;
};
export type AutoApproveUsage = {
  date: string; auto_approved_count: number; auto_sims_used: number; by_category: Record<string, number>;
};
export type AutoApproveLogEntry = {
  at: string; pending_id: string | null; title: string; kind: string; action: string | null;
  category: string; decision: string; reason: string; estimated_sims: number; mission_id: string | null;
};
export type AutoApproveState = SubmissionPolicy & {
  policy: AutoApprovePolicy; usage_today: AutoApproveUsage; recent_log: AutoApproveLogEntry[]; hard_blocked: string[];
};
export type AutoApproveSweepResult = {
  approved: string[]; skipped: string[]; denied: string[]; errors: string[]; state: AutoApproveState;
};
export type StudioEvent = { event: "studio.context"; project_id: string; data: StudioContext; at?: string; thread_id?: never };
type Events = {
  "thread.delta": { sessionUpdate: string; content?: string | { text?: string }; title?: string };
  "thread.status": Pick<Thread, "status" | "last_error">;
  "job.updated": { id: string; kind: string; status: string; done: number; total: number; percent: number };
  "pending.created": PendingWrite; "pending.resolved": PendingWrite;
  "auto_approve.updated": { project_id: string; enabled: boolean; kill_switch: boolean };
  "watch.updated": WatchRun; "gate.completed": GateRun; "ui.cmd": Command; "ui.ack": Ack;
};
export type LabEvent = StudioEvent | {
  [K in keyof Events]: { event: K; data: Events[K]; at: string; project_id?: string; thread_id?: string }
}[keyof Events] | { event: "mission.updated"; data: { mission_id: string }; at: string; project_id?: string; thread_id?: string };
export type MissionBlueprint = {
  id: string; label: string; track: ResearchTrack | "SUPER";
  target_view: "master" | "super" | "portfolio";
  playbooks: string[]; summary: string; default_send_cap: number;
};
export type MissionStage = {
  id: "discover" | "synthesize" | "orchestrate" | "gate" | "triage";
  label: string; state: "done" | "active" | "waiting" | "pending";
};
export type OrchestratorLogEntry = { at: string; event: string; cycle: number; summary: string };
export type MissionSummary = {
  id: string; project_id: string; blueprint_id: string; title: string;
  objective: string; track: ResearchTrack | "SUPER";
  scope: {
    instrument: string; region: string; delay: number; universe: string;
    neutralization: string; decay: number; truncation: number;
  };
  datasets: string[]; fields: string[]; send_cap: number | null;
  autonomy_mode: string; thread_id: string;
  auto_approve_mode?: AutoApproveMode;
  auto_orchestrate: boolean; paused: boolean; cycle: number; max_cycles: number | null;
  phase: string; orchestrator_log: OrchestratorLogEntry[];
  target_view: "master" | "super" | "portfolio";
  split_enabled: boolean; created_at: string; updated_at: string;
  status: "queued" | "running" | "waiting_approval" | "completed" | "stopped" | "error";
  thread: {
    id: string; title: string; status: string; agent_id?: string | null;
    model_id?: string | null; effort?: string | null;
    access: string; last_error?: string | null; updated_at: string;
  };
  tool_calls_count: number; recent_tools: string[]; tokens_total: number;
  pending_approvals: {
    pending_count: number; approved_count: number;
    items: { id: string; title: string; kind: string; status: string }[];
  };
  stages: MissionStage[];
};
export type QuantJobLogEntry = {
  at: number; level: "info" | "warn" | "error"; message: string; done: number; total: number;
};
export type QuantJobDetail = {
  id: string; kind: string; status: string; message: string; done: number; total: number;
  error: string; result_json: string; checkpoint_json: string; created_at: number; updated_at: number;
  started_at: number | null; finished_at: number | null; elapsed_ms: number; percent: number;
  eta_seconds: number | null; logs: QuantJobLogEntry[]; result_summary: Record<string, unknown>;
};
export type ActivityThread = Thread & {
  tool_calls_count: number; last_tool: string | null; tokens_total: number; elapsed_ms: number;
  created_at: string; updated_at: string;
};
export type ActivityMasterRun = {
  id: string; kind: "regular" | "super"; state: string; track: string; strategy_id: string;
  revision: number; send_used: number; send_cap: number; updated_at: number;
};
export type ActivitySnapshot = {
  summary: {
    active_total: number; active_quant_jobs: number; running_threads: number; active_missions: number;
    waiting_approvals: number; completed_24h: number; failed_24h: number;
  };
  quant_jobs: QuantJobDetail[]; agent_threads: ActivityThread[]; missions: MissionSummary[];
  master_runs: ActivityMasterRun[];
};
