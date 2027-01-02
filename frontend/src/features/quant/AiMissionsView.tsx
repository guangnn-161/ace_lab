import { useCallback, useEffect, useState } from "react";
import { LiveActivityBoard } from "../../components/LiveJobsDrawer";
import { api, del, describe, patch, post, useEvents, useResource } from "../../lib/api";
import { rows, scopeLabel, scopeQuery, str, studioPost } from "../../lib/studioApi";
import { submissionStatus } from "../../lib/submission";
import type { AutoApproveMode, AutoApproveState, MissionBlueprint, MissionSummary, Status, Thread } from "../../lib/types";
import { Badge, Sections, useTask, type QuantProps } from "./shared";

type Props = QuantProps & {
  section?: string;
  choose?: (s: string) => void;
  projectId?: string;
  status?: Status;
  onOpenThread: (thread: Thread) => void;
  openApprovals: () => void;
  revision: number;
};

const FALLBACK_BLUEPRINTS: MissionBlueprint[] = [
  {
    id: "power_pool_hunt", label: "Power Pool Discovery & Run", track: "POWER_POOL",
    target_view: "master", playbooks: ["wqb-data-discovery", "wqb-fastexpr-architect", "wqb-master-regular"],
    summary: "Virgin fields → PP-budget FastExpr (≤8 ops, ≤3 fields) → Master Regular quote", default_send_cap: 100,
  },
  {
    id: "regular_evolve", label: "Regular Multi-Engine Evolution", track: "REGULAR",
    target_view: "master", playbooks: ["wqb-master-regular", "wqb-fastexpr-architect"],
    summary: "Import history + feed → forge/memetic/evolution → preflight & quote", default_send_cap: 100,
  },
  {
    id: "atom_single_dataset", label: "ATOM Single-Dataset Sprint", track: "ATOM",
    target_view: "master", playbooks: ["wqb-data-discovery", "wqb-master-regular"],
    summary: "Lock 1 dataset (same_dataset_only) → distinct signals → ATOM draft & quote", default_send_cap: 100,
  },
  {
    id: "super_alpha_combo", label: "Master SuperAlphas Pipeline", track: "SUPER",
    target_view: "super", playbooks: ["wqb-master-super"],
    summary: "Vocab → Selection (≥10) + Combo → 0-spend Source Manifest → Super quote", default_send_cap: 20,
  },
  {
    id: "rescue_and_tune", label: "Rescue Near-Miss Alphas", track: "REGULAR",
    target_view: "master", playbooks: ["wqb-simulation-tuner", "wqb-master-regular"],
    summary: "Mine near-miss sim_results → rescue_tuner / closed_loop repairs → quote", default_send_cap: 100,
  },
  {
    id: "submission_prep", label: "Submission Readiness & Batch Prep", track: "POWER_POOL",
    target_view: "portfolio", playbooks: ["wqb-submission-readiness", "ace-research-guide"],
    summary: "Leaderboard triage → Dossier + Local PnL Corr → Propose stage/review/dispatch", default_send_cap: 0,
  },
];

const STATUS_LABEL: Record<MissionSummary["status"], string> = {
  queued: "Queued",
  running: "Running",
  waiting_approval: "Waiting Approval",
  completed: "Completed",
  stopped: "Stopped",
  error: "Error",
};

function statusTone(status: MissionSummary["status"]) {
  if (status === "running" || status === "completed") return "pass";
  if (status === "error") return "fail";
  return "warn";
}

function targetLabel(view: MissionSummary["target_view"]) {
  if (view === "super") return "Open Master SuperAlphas →";
  if (view === "portfolio") return "Open Alpha Rankings →";
  return "Open Master Regular →";
}

function autoEnabled(m: MissionSummary) {
  return (m.auto_orchestrate ?? true) && !m.paused;
}

const approvalModes: Record<AutoApproveMode, { label: string; badge: string; className: string }> = {
  inherit: { label: "Inherit Project", badge: "Inherit", className: "badge" },
  full_research: { label: "Full Research (Local+0-Spend+Sims)", badge: "Auto: Full", className: "badge pass" },
  zero_spend: { label: "Safe 0-Spend Only", badge: "Auto: 0-Spend", className: "badge pass" },
  off: { label: "Manual Only", badge: "Manual Gate", className: "badge warn" },
};
const approvalOptions = Object.entries(approvalModes).map(([mode, { label }]) =>
  <option key={mode} value={mode}>{label}</option>);

function ApprovalBadge({ mode = "inherit" }: { mode?: AutoApproveMode }) {
  const { badge, className } = approvalModes[mode];
  return <span className={className}>{badge}</span>;
}

export function AiMissionsView({
  ctx, update, go, projectId, status, onOpenThread, openApprovals, revision, section = "missions", choose,
}: Props) {
  const [blueprints, setBlueprints] = useState<MissionBlueprint[]>(FALLBACK_BLUEPRINTS);
  const [missions, setMissions] = useState<MissionSummary[]>([]);
  const [selectedBp, setSelectedBp] = useState<string>("power_pool_hunt");
  const [objective, setObjective] = useState("");
  const [agentId, setAgentId] = useState("");
  const [sendCap, setSendCap] = useState<number>();
  const [unlimitedSims, setUnlimitedSims] = useState(false);
  const [unlimitedCycles, setUnlimitedCycles] = useState(false);
  const [splitEnabled, setSplitEnabled] = useState(false);
  const [autoOrchestrate, setAutoOrchestrate] = useState(true);
  const [approvalMode, setApprovalMode] = useState<AutoApproveMode>("inherit");
  const autoApprove = useResource<AutoApproveState>(projectId ? `/projects/${encodeURIComponent(projectId)}/auto-approve` : "", revision);
  const policy = autoApprove.data?.policy;
  const [maxCycles, setMaxCycles] = useState(3);
  const [loadError, setLoadError] = useState("");
  const [queueError, setQueueError] = useState("");
  const task = useTask();

  const activeBp = blueprints.find(b => b.id === selectedBp) ?? blueprints[0];

  useEffect(() => {
    void api<{ blueprints: MissionBlueprint[] }>("/missions/blueprints")
      .then(res => { if (Array.isArray(res.blueprints) && res.blueprints.length) setBlueprints(res.blueprints); })
      .catch(() => {});
  }, []);

  const refreshMissions = useCallback(async () => {
    if (!projectId || section === "jobs") return;
    try {
      const res = await api<{ missions: MissionSummary[] }>(`/projects/${encodeURIComponent(projectId)}/missions`);
      setMissions(res.missions ?? []);
      setLoadError("");
    } catch (e) {
      setLoadError(describe(e));
    }
  }, [projectId, section]);

  useEffect(() => { void refreshMissions(); }, [refreshMissions, revision]);

  const anyRunning = missions.some(m => m.status === "running");
  useEffect(() => {
    if (!anyRunning || section === "jobs") return;
    const timer = window.setInterval(() => { void refreshMissions(); }, 4000);
    return () => window.clearInterval(timer);
  }, [anyRunning, refreshMissions, section]);

  useEvents(event => {
    if (event.project_id && projectId && event.project_id !== projectId) return;
    if (event.event === "auto_approve.updated" && event.data.project_id === projectId) autoApprove.refresh();
    if (event.event === "mission.updated" || event.event === "pending.created" || event.event === "pending.resolved") {
      void refreshMissions();
    }
  });

  function chooseBlueprint(bp: MissionBlueprint) {
    setSelectedBp(bp.id);
    setSendCap(undefined);
    setUnlimitedSims(false);
  }

  function launch() {
    if (!projectId || !activeBp) return;
    void task.run(async () => {
      const res = await post<{ mission: MissionSummary; thread: Thread }>(
        `/projects/${encodeURIComponent(projectId)}/missions`,
        {
          blueprint_id: activeBp.id,
          objective: objective.trim(),
          track: activeBp.track,
          scope: {
            instrument: ctx.instrument,
            region: ctx.region,
            delay: ctx.delay,
            universe: ctx.universe,
            neutralization: ctx.neutralization,
            decay: ctx.decay,
            truncation: ctx.truncation,
          },
          datasets: ctx.selected_datasets,
          fields: ctx.selected_fields,
          send_cap: unlimitedSims ? null : sendCap ?? activeBp.default_send_cap,
          agent_id: agentId || undefined,
          split_enabled: splitEnabled,
          auto_orchestrate: autoOrchestrate,
          auto_approve_mode: approvalMode,
          max_cycles: unlimitedCycles ? null : maxCycles,
          auto_start: true,
        },
      );
      setObjective("");
      await refreshMissions();
      onOpenThread(res.thread);
    });
  }

  function openMissionThread(m: MissionSummary) {
    onOpenThread({
      id: m.thread.id,
      title: m.thread.title,
      agent_id: m.thread.agent_id || "codex-acp",
      model_id: m.thread.model_id ?? null,
      effort: (m.thread.effort as Thread["effort"]) ?? null,
      parent_thread_id: null,
      access: (m.thread.access as Thread["access"]) || "read_write",
      status: (m.thread.status as Thread["status"]) || "ready",
      last_error: m.thread.last_error ?? null,
    });
  }

  function continueMission(m: MissionSummary) {
    if (!projectId) return;
    void task.run(async () => {
      await post(`/projects/${encodeURIComponent(projectId)}/missions/${encodeURIComponent(m.id)}/continue`, {
        instruction: "",
        auto_start: true,
      });
      await refreshMissions();
      openMissionThread(m);
    });
  }

  function updateOrchestration(m: MissionSummary, changes: Partial<Pick<MissionSummary, "paused" | "auto_orchestrate" | "auto_approve_mode">>) {
    if (!projectId) return;
    void task.run(async () => {
      const { mission } = await patch<{ mission: MissionSummary }>(
        `/projects/${encodeURIComponent(projectId)}/missions/${encodeURIComponent(m.id)}/orchestration`,
        changes,
      );
      setMissions(current => current.map(item => item.id === m.id ? mission : item));
    });
  }

  function stopMission(m: MissionSummary) {
    if (!projectId) return;
    void task.run(async () => {
      await post(`/projects/${encodeURIComponent(projectId)}/missions/${encodeURIComponent(m.id)}/stop`, {});
      await refreshMissions();
    });
  }

  function removeMission(m: MissionSummary) {
    if (!projectId) return;
    void task.run(async () => {
      await del(`/projects/${encodeURIComponent(projectId)}/missions/${encodeURIComponent(m.id)}`);
      await refreshMissions();
    });
  }

  async function validateAllQueued() {
    if (!ctx.draft_expressions.length) return;
    setQueueError("");
    try {
      const lookup = scopeQuery(ctx);
      lookup.set("field_ids", ctx.selected_fields.join(","));
      const results = rows(await studioPost("generate/validate", {
        expressions: ctx.draft_expressions.map(d => d.expression),
        multi_field: true,
      }), "results");
      await update(c => ({
        draft_expressions: c.draft_expressions.map((d, i) => {
          const r = results.find(item => str(item.expr) === d.expression) ?? results[i];
          return typeof r?.ok === "boolean"
            ? { ...d, validation_status: r.ok ? "valid" : "invalid" }
            : d;
        }),
      }));
    } catch (e) {
      setQueueError(describe(e));
    }
  }

  function dedupeQueued() {
    const seen = new Set<string>();
    void update(c => ({
      draft_expressions: c.draft_expressions.filter(d => {
        const key = d.expression.trim();
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      }),
    }));
  }

  const tabs = <Sections tabs={{ missions: "Missions", jobs: "Live Jobs & Activity" }}
    section={section === "jobs" ? "jobs" : "missions"} choose={choose ?? (s => go("alpha", s))} />;
  if (section === "jobs") return <div className="stack quant missions-view">
    {tabs}
    <LiveActivityBoard projectId={projectId} revision={revision} onOpenThread={onOpenThread}
      onNavigate={go} openApprovals={openApprovals} />
  </div>;

  const adapters = Object.entries(status?.adapters ?? {}).filter(([, info]) => info.available);
  const waitingTotal = missions.reduce((sum, m) => sum + m.pending_approvals.pending_count, 0);

  return <div className="stack quant missions-view">
    {tabs}
    <header className="row wrap" style={{ gap: 10 }}>
      <div className="grow" style={{ minWidth: 240 }}>
        <small>{scopeLabel(ctx)} · Full AI Workflow</small>
        <h1 style={{ margin: "2px 0 0" }}>AI Missions</h1>
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <span className={"autonomy-pill" + (policy?.kill_switch ? " fail" : policy?.enabled ? " pass" : "")}>
          <i className="dot" />{policy?.kill_switch ? "Kill Switch Active" : policy?.enabled ? "Auto-Approve ON" : "Auto-Approve OFF"}
          {" · "}{submissionStatus(policy)}
        </span>
        {waitingTotal > 0 && <button type="button" className="warn" onClick={openApprovals}>
          Review Approvals ({waitingTotal})
        </button>}
        <button type="button" onClick={() => { autoApprove.refresh(); void refreshMissions(); }}>Refresh</button>
      </div>
    </header>

    {(loadError || autoApprove.error || task.error !== undefined) && <div role="alert" className="notice">
      {loadError || autoApprove.error || describe(task.error)}
    </div>}

    <section className="panel stack" style={{ gap: 12 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>Launch AI Mission</h2>
        <button type="button" className="quiet" onClick={() => go("data")}>
          {ctx.selected_fields.length || ctx.selected_datasets.length
            ? `${ctx.selected_datasets.length} datasets · ${ctx.selected_fields.length} fields pinned →`
            : "AI Auto-Discover (or pin fields in Data & Catalog →)"}
        </button>
      </div>

      <div className="mission-blueprints" role="radiogroup" aria-label="Mission blueprints">
        {blueprints.map(bp => {
          const selected = bp.id === activeBp?.id;
          return <button key={bp.id} type="button" role="radio" aria-checked={selected}
            className={"mission-bp" + (selected ? " active" : "")}
            onClick={() => chooseBlueprint(bp)}>
            <div className="row wrap" style={{ gap: 6 }}>
              <strong className="grow">{bp.label}</strong>
              <Badge value={bp.track} />
            </div>
            <p>{bp.summary}</p>
            <small>{bp.playbooks.join(" · ")}</small>
          </button>;
        })}
      </div>

      <div className="mission-config row wrap">
        <label className="grow" style={{ minWidth: 220 }}>
          Objective / Thesis (optional)
          <input maxLength={2000} value={objective} onChange={e => setObjective(e.target.value)}
            placeholder={activeBp ? `Default: ${activeBp.summary}` : "Describe your research objective"} />
        </label>
        <label>
          Agent
          <select aria-label="Mission agent" value={agentId} onChange={e => setAgentId(e.target.value)}>
            <option value="">Auto (routing)</option>
            {adapters.map(([id]) => <option key={id} value={id}>{id}</option>)}
          </select>
        </label>
        <label>
          Sim Cap
          <input type="number" min={0} step={1} value={sendCap ?? activeBp.default_send_cap}
            disabled={unlimitedSims} style={{ width: 90 }}
            onChange={e => setSendCap(Math.max(0, Math.trunc(Number(e.target.value) || 0)))} />
        </label>
        <label className="row mission-split-toggle">
          <input type="checkbox" checked={unlimitedSims} onChange={e => setUnlimitedSims(e.target.checked)} />
          Unlimited sims (local)
        </label>
        <label>Auto-Approve
          <select aria-label="Mission auto-approve" value={approvalMode}
            onChange={e => setApprovalMode(e.target.value as AutoApproveMode)}>
            {approvalOptions}
          </select>
        </label>
        <label className="row mission-split-toggle">
          <input type="checkbox" checked={splitEnabled} onChange={e => setSplitEnabled(e.target.checked)} />
          <span>Multi-Agent Split (2)</span>
        </label>
        <label className="row mission-split-toggle" title="Automatically resume next 0-spend phase after you approve in Approvals">
          <input type="checkbox" checked={autoOrchestrate} onChange={e => setAutoOrchestrate(e.target.checked)} />
          <span>Auto-Orchestrate</span>
        </label>
        <label>
          Max Cycles
          <input type="number" min={1} step={1} value={maxCycles} disabled={unlimitedCycles} style={{ width: 90 }}
            onChange={e => setMaxCycles(Math.max(1, Math.trunc(Number(e.target.value) || 1)))} />
        </label>
        <label className="row mission-split-toggle">
          <input type="checkbox" checked={unlimitedCycles} onChange={e => setUnlimitedCycles(e.target.checked)} />
          Unlimited cycles
        </label>
        <button type="button" className="primary mission-launch-btn" disabled={!projectId || task.busy || policy?.kill_switch} onClick={launch}>
          {task.busy ? "Launching…" : "Launch AI Mission"}
        </button>
      </div>
      <small>Sim Cap is the campaign budget. Set it to 0 for zero spend. Unlimited still follows BRAIN quotas,
        rate limits and mandatory approvals.</small>
    </section>

    <section className="stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>Active &amp; Recent Missions <span className="count">{missions.length}</span></h2>
        <button type="button" className="quiet" onClick={() => go("master", "pool")}>Master Regular →</button>
        <button type="button" className="quiet" onClick={() => go("super", "studio")}>Master SuperAlphas →</button>
      </div>

      {!missions.length ? <section className="panel stack">
        <p style={{ margin: 0 }}>
          No AI Missions launched yet. Pick a blueprint and an approval mode above.
          {" "}Review the project submission policy in Approvals.
        </p>
      </section> : missions.map(m => <article key={m.id} className="panel stack mission-card">
        <div className="row wrap" style={{ gap: 8 }}>
          <div className="grow" style={{ minWidth: 220 }}>
            <div className="row wrap" style={{ gap: 6 }}>
              <strong>{m.title}</strong>
              <Badge value={m.track} />
              <span className={"badge " + statusTone(m.status)}>{STATUS_LABEL[m.status]}</span>
              <span className="badge">Cycle {m.cycle ?? 1}/{m.max_cycles ?? "Unlimited"}</span>
              <span className={autoEnabled(m) ? "badge pass" : "badge warn"}>
                {m.paused ? "Paused" : autoEnabled(m) ? "Orchestration: ON" : "Orchestration: OFF"}
              </span>
              <ApprovalBadge mode={m.auto_approve_mode} />
            </div>
            <small>
              {m.scope.region} · D{m.scope.delay} · {m.scope.universe} · {m.scope.neutralization} ·
              {" "}Campaign budget {m.send_cap ?? "Unlimited (local)"} · {m.fields.length ? `${m.fields.length} pinned fields` : "AI Auto-Discover"}
            </small>
          </div>
          <div className="row wrap" style={{ gap: 6 }}>
            <small className="budget-pill">{m.tool_calls_count} tool calls</small>
            <small className="budget-pill">{m.tokens_total.toLocaleString()} tok</small>
          </div>
        </div>

        <div className="mission-stepper" role="list" aria-label="Mission stages">
          {m.stages.map((st, idx) => <div key={st.id} role="listitem"
            className={"mission-stage " + st.state}>
            <span className="stage-idx">{st.state === "done" ? "✓" : idx + 1}</span>
            <span>{st.label}</span>
          </div>)}
        </div>

        {m.objective && <p className="mission-objective">{m.objective}</p>}

        {m.recent_tools.length > 0 && <div className="row wrap" style={{ gap: 5 }}>
          <small>Recent tools:</small>
          {m.recent_tools.map((t, i) => <code key={`${t}-${i}`} className="tool-chip">{t}</code>)}
        </div>}

        {m.thread.last_error && <div role="alert" className="notice">{m.thread.last_error}</div>}

        <details className="orch-log">
          <summary>Orchestrator Log ({m.orchestrator_log?.length ?? 0})</summary>
          <div>{m.orchestrator_log?.map((entry, i) => <div className="row wrap" key={entry.at + "-" + i}>
            <time dateTime={entry.at}>{new Date(entry.at).toLocaleString()}</time>
            <span className="badge">{entry.event}</span>
            <code>Cycle {entry.cycle}</code>
            <span className="grow">{entry.summary}</span>
          </div>)}</div>
        </details>

        <div className="row wrap" style={{ gap: 6 }}>
          <button type="button" className="primary" onClick={() => openMissionThread(m)}>Open Live Thread</button>
          <button type="button" disabled={task.busy || policy?.kill_switch} onClick={() =>
            updateOrchestration(m, autoEnabled(m) ? { paused: true } : { auto_orchestrate: true, paused: false })}>
            {autoEnabled(m) ? "Pause Auto" : "Resume Auto"}
          </button>
          <select aria-label="Mission auto-approve override" value={m.auto_approve_mode ?? "inherit"} disabled={task.busy}
            onChange={e => updateOrchestration(m, { auto_approve_mode: e.target.value as AutoApproveMode })}>
            {approvalOptions}
          </select>
          {m.pending_approvals.pending_count > 0 && <button type="button" className="warn" onClick={openApprovals}>
            Review Approvals ({m.pending_approvals.pending_count})
          </button>}
          {(m.status === "waiting_approval" || m.status === "completed" || m.status === "stopped") &&
            <button type="button" disabled={task.busy || policy?.kill_switch} onClick={() => continueMission(m)}>Continue After Approval</button>}
          <button type="button" onClick={() => go(m.target_view, m.target_view === "portfolio" ? "rankings" : undefined)}>
            {targetLabel(m.target_view)}
          </button>
          {m.status === "running" && <button type="button" disabled={task.busy} onClick={() => stopMission(m)}>Stop</button>}
          <div className="grow" />
          <button type="button" className="quiet" disabled={task.busy} onClick={() => removeMission(m)}>Remove</button>
        </div>
      </article>)}
    </section>

    <details className="panel" open={ctx.draft_expressions.length > 0}>
      <summary className="row wrap" style={{ gap: 8, cursor: "pointer" }}>
        <strong>AI Candidate Queue ({ctx.draft_expressions.length})</strong>
        <small className="grow">Staged expressions handed off by agents for Master Regular</small>
      </summary>
      <div className="stack" style={{ marginTop: 10 }}>
        {queueError && <p className="warn" role="alert">{queueError}</p>}
        <div className="row wrap" style={{ gap: 6 }}>
          <button type="button" disabled={!ctx.draft_expressions.length} onClick={() => void validateAllQueued()}>Validate All</button>
          <button type="button" disabled={ctx.draft_expressions.length < 2} onClick={dedupeQueued}>Dedupe</button>
          <button type="button" disabled={!ctx.draft_expressions.length} onClick={() => void update(() => ({ draft_expressions: [] }))}>Clear All</button>
          <button type="button" className="primary" disabled={!ctx.draft_expressions.length} onClick={() => go("master", "pool")}>
            Send All to Master Regular →
          </button>
          <div className="grow" />
          <button type="button" className="quiet" onClick={() => go("master", "override")}>
            Inspect manually in Master Regular →
          </button>
        </div>
        {!ctx.draft_expressions.length ? <p style={{ margin: 0 }}>
          No queued candidates yet. Launch an AI Mission or click <code>→ Queue Candidate</code> on any code block in Assistant Chat.
        </p> : <div className="scroll ledger"><table>
          <thead><tr><th>Source</th><th>Status</th><th>Expression</th><th>Action</th></tr></thead>
          <tbody>{ctx.draft_expressions.slice().reverse().map(d => <tr key={d.id}>
            <td><span className="badge">{d.source}</span></td>
            <td><Badge value={d.validation_status ?? "unvalidated"} /></td>
            <td><code className="result-expr">{d.expression}</code></td>
            <td><button type="button" onClick={() => void update(c => ({
              draft_expressions: c.draft_expressions.filter(x => x.id !== d.id),
            }))}>Remove</button></td>
          </tr>)}</tbody>
        </table></div>}
      </div>
    </details>
  </div>;
}
