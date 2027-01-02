import { useCallback, useContext, useEffect, useState } from "react";
import { formatElapsed } from "../../components/LiveJobsDrawer";
import { SessionContext } from "../../components/SessionRequiredBanner";
import { api, post, useEvents } from "../../lib/api";
import { num, rows, scopeLabel, type Row } from "../../lib/studioApi";
import type { BridgeOverview, ExecutiveRunSummary, ProjectOverview } from "../../lib/types";
import { RankedTable, TrackPills } from "./AlphaRankingsPanel";
import { Badge, Card, metric, Table, useStudio, type QuantProps } from "./shared";

const topTracks = { POWER_POOL: "Power Pool", REGULAR: "Regular", SUPER: "Super" };
const steps = [
  ["data", "1. Data & Catalog"],
  ["alpha", "2. AI Missions"],
  ["master", "3. Master Regular"],
  ["super", "4. Master SuperAlphas"],
  ["portfolio", "5. Portfolio & Ops"],
] as const;

type Props = QuantProps & {
  projectId?: string;
  title?: string;
  bridge?: BridgeOverview | null;
  pending?: number;
  jobs: ReturnType<typeof useStudio>;
  activeJobs?: Row[];
  openApprovals?: () => void;
};

function fmtPct(rate?: number | null) {
  if (rate === null || rate === undefined || Number.isNaN(rate)) return "—";
  return `${(rate * 100).toFixed(1)}%`;
}

function fmtNum(val?: number | null, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return Number(val).toFixed(digits);
}

function RunProgressBar({ used, cap }: { used: number; cap: number | null }) {
  if (cap === null) return <small>{used} / Unlimited</small>;
  const pct = cap > 0 ? Math.min(100, Math.round((used / cap) * 100)) : 0;
  return <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 110 }}>
    <div style={{ flex: 1, height: 6, borderRadius: 4, background: "rgba(128,128,128,0.22)", overflow: "hidden" }}>
      <div style={{ width: `${pct}%`, height: "100%", background: pct >= 100 ? "#d97706" : "#2563eb" }} />
    </div>
    <small style={{ fontVariantNumeric: "tabular-nums" }}>{used}/{cap}</small>
  </div>;
}

export function CommandCenterView({ ctx, update, go, ask, projectId, title, bridge, pending, jobs, activeJobs, openApprovals }: Props) {
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [ovError, setOvError] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [feedTab, setFeedTab] = useState<"passing" | "recent" | "agents">("passing");
  const [topTrack, setTopTrack] = useState<keyof typeof topTracks>("POWER_POOL");
  const recent = useStudio("analytics/results?limit=10", 30000);
  const { signIn, revision: sessionRevision } = useContext(SessionContext);

  const loadOverview = useCallback(async () => {
    if (!projectId) return;
    try {
      const data = await api<ProjectOverview>(`/projects/${encodeURIComponent(projectId)}/overview`);
      setOverview(data);
      setOvError("");
    } catch (e) {
      setOvError(e instanceof Error ? e.message : "Failed to load overview");
    }
  }, [projectId]);

  useEffect(() => {
    void loadOverview();
    const timer = window.setInterval(() => { void loadOverview(); }, 20000);
    return () => window.clearInterval(timer);
  }, [loadOverview, sessionRevision]);

  useEvents(event => {
    if (event.project_id && projectId && event.project_id !== projectId) return;
    if (event.event === "pending.created" || event.event === "pending.resolved" || event.event === "thread.status") {
      void loadOverview();
    }
  });

  async function syncSkills() {
    if (!projectId || syncing) return;
    setSyncing(true);
    try {
      await post(`/projects/${encodeURIComponent(projectId)}/skills/sync`);
      await loadOverview();
    } finally {
      setSyncing(false);
    }
  }

  function jumpRun(kind: "master" | "super", runId: string) {
    if (kind === "master") {
      void update(() => ({ active_master_run_id: runId }));
      go("master", "pool");
    } else {
      void update(() => ({ active_super_run_id: runId }));
      go("super", "studio");
    }
  }

  const exec = overview?.executive ?? null;
  const ranked = exec?.ranked_top;
  const session = overview?.engine.session ?? bridge?.session;
  const kStatus = overview?.engine.katyusha_status ?? bridge?.status ?? "—";
  const sim = exec?.sim_totals;
  const mr = exec?.master_regular;
  const ms = exec?.master_super;
  const tracks = exec?.tracks ?? {};
  const best = exec?.best_passing?.[0];
  const skills = overview?.skills;
  const alerts = overview?.attention_alerts ?? [];
  const pendCount = overview?.governance.pending_count ?? pending ?? 0;

  return <div className="stack quant" style={{ gap: 14 }}>
    <header className="row wrap" style={{ gap: 10 }}>
      <div className="grow" style={{ minWidth: 220 }}>
        <small>Executive Command Center · 0 BRAIN Calls</small>
        <h1 style={{ margin: "2px 0 0" }}>{title ?? overview?.project.name ?? "—"}</h1>
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <button onClick={() => void loadOverview()}>Refresh</button>
        <span className="badge"><i className={kStatus === "online" ? "dot" : "dot amber"} /> {kStatus === "online" ? "Engine · Embedded" : `Engine ${kStatus}`}</span>
        <button onClick={signIn}>
          <i className={session?.ok ? "dot" : "dot amber"} /> BRAIN · {session?.ok ? session.remaining_human || "Active" : "Sign in"}
        </button>
        <span className="badge">Mode: {overview?.governance.permission_mode ?? "—"}</span>
        {skills && <button className={skills.sync_drift ? "warn" : "quiet"} disabled={syncing}
          onClick={() => skills.sync_drift ? void syncSkills() : go("skills")}>
          Skills {skills.synced_disk_count}/{skills.enabled_count}{skills.sync_drift ? " · Sync" : " synced"}
        </button>}
        <button onClick={() => ask(
          "Give me a concise executive brief based on ace_lab_lab_overview for " + scopeLabel(ctx) +
          ", highlighting active Master Regular / Master SuperAlphas runs, pending approvals, and the highest-ROI next step."
        )}>Ask Agent Brief</button>
        <button className="primary" onClick={() => go("alpha")}>Launch AI Mission</button>
      </div>
    </header>

    {ovError && <div role="alert" className="panel">{ovError}</div>}

    {alerts.length > 0 && <section className="panel stack" style={{ borderColor: "rgba(217,119,6,0.5)", gap: 8 }}>
      <strong style={{ fontSize: 13 }}>Attention Required ({alerts.length})</strong>
      <div className="row wrap" style={{ gap: 8 }}>
        {alerts.map(a => <button key={a.code} className="quiet" style={{ border: "1px solid rgba(217,119,6,0.4)", borderRadius: 6, padding: "4px 10px" }}
          onClick={() => {
            if (a.target === "approvals") openApprovals?.();
            else if (a.target === "session") signIn();
            else if (a.target === "master" || a.target === "super" || a.target === "skills") go(a.target);
          }}>
          <i className="dot amber" /> {a.message}
        </button>)}
      </div>
    </section>}

    <section className="exec-kpis">
      <div className="panel stack" style={{ gap: 4 }}>
        <small>Simulated · Pass Rate</small>
        <strong style={{ fontSize: 22 }}>{metric(sim?.total)} <small style={{ fontSize: 13, fontWeight: 500 }}>({fmtPct(sim?.pass_rate)})</small></strong>
        <small>Reg {metric(sim?.regular_total)} ({metric(sim?.regular_passed)} pass) · Super {metric(sim?.super_total)} ({metric(sim?.super_passed)} pass)</small>
      </div>
      <div className="panel stack" style={{ gap: 4 }}>
        <small>Master Regular Fleet</small>
        <strong style={{ fontSize: 22 }}>{metric(mr?.active_runs ?? 0)} active <small style={{ fontSize: 13, fontWeight: 500 }}>/ {metric(mr?.total_runs ?? 0)}</small></strong>
        <small>Send budget {metric(mr?.send_used ?? 0)} / {mr?.send_cap === null ? "Unlimited" : metric(mr?.send_cap ?? 0)}</small>
      </div>
      <div className="panel stack" style={{ gap: 4 }}>
        <small>Master SuperAlphas Fleet</small>
        <strong style={{ fontSize: 22 }}>{metric(ms?.active_runs ?? 0)} active <small style={{ fontSize: 13, fontWeight: 500 }}>/ {metric(ms?.total_runs ?? 0)}</small></strong>
        <small>{metric(ms?.total_pairs ?? 0)} pairs · {metric(ms?.usable_selections ?? 0)} usable sel (&ge;10)</small>
      </div>
      <div className="panel stack" style={{ gap: 4 }}>
        <small>Best Passing Alpha</small>
        <strong style={{ fontSize: 22 }}>{best ? `F ${fmtNum(best.fitness)}` : "—"}</strong>
        <small>{best ? `S ${fmtNum(best.sharpe)} · ${best.region} D${best.delay} · ${best.alpha_source}` : "No passing alpha yet"}</small>
      </div>
      <div className="panel stack" style={{ gap: 4 }}>
        <small>Track Readiness (Staged)</small>
        <strong style={{ fontSize: 18 }}>REG {tracks.REGULAR?.staged ?? 0} · PP {tracks.POWER_POOL?.staged ?? 0} · ATOM {tracks.ATOM?.staged ?? 0}</strong>
        <small>PP absent never locks REGULAR · ATOM est.</small>
      </div>
      <div className="panel stack" style={{ gap: 4 }}>
        <small>AI &amp; Governance</small>
        <strong style={{ fontSize: 22 }}>{pendCount} pending</strong>
        <small>{overview?.threads.running ?? 0} running threads · {activeJobs?.length ?? 0} active jobs</small>
      </div>
    </section>

    <section style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 460px), 1fr))", gap: 12 }}>
      <section className="panel stack" style={{ gap: 8 }}>
        <div className="row wrap">
          <h2 className="grow" style={{ margin: 0 }}>Master Regular Runs</h2>
          <button className="quiet" onClick={() => go("master", "pool")}>Open Master Regular →</button>
        </div>
        {(mr?.runs?.length ?? 0) === 0 ? <p style={{ margin: 0 }}>No Master Regular runs yet.</p>
          : <div className="scroll nowrap-table"><table><thead><tr><th>Run</th><th>State</th><th>Track</th><th>Engine</th><th>Send</th></tr></thead>
            <tbody>{mr!.runs.map((r: ExecutiveRunSummary) => <tr key={r.run_id} style={{ cursor: "pointer" }} onClick={() => jumpRun("master", r.run_id)}>
              <td><code>{r.run_id.slice(0, 10)}</code></td>
              <td><Badge value={r.state} /></td>
              <td>{r.track ?? "REGULAR"}</td>
              <td>{r.strategy_id}</td>
              <td><RunProgressBar used={r.send_used} cap={r.send_cap} /></td>
            </tr>)}</tbody></table></div>}
      </section>

      <section className="panel stack" style={{ gap: 8 }}>
        <div className="row wrap">
          <h2 className="grow" style={{ margin: 0 }}>Master SuperAlphas Runs</h2>
          <button className="quiet" onClick={() => go("super", "studio")}>Open Master SuperAlphas →</button>
        </div>
        {(ms?.runs?.length ?? 0) === 0 ? <p style={{ margin: 0 }}>No Master SuperAlphas runs yet.</p>
          : <div className="scroll nowrap-table"><table><thead><tr><th>Run</th><th>State</th><th>Engine</th><th>Send</th><th>Preview</th></tr></thead>
            <tbody>{ms!.runs.map((r: ExecutiveRunSummary) => <tr key={r.run_id} style={{ cursor: "pointer" }} onClick={() => jumpRun("super", r.run_id)}>
              <td><code>{r.run_id.slice(0, 10)}</code></td>
              <td><Badge value={r.state} /></td>
              <td>{r.strategy_id}</td>
              <td><RunProgressBar used={r.send_used} cap={r.send_cap} /></td>
              <td><small>{r.preview_used ?? 0}/{r.preview_cap === null ? "Unlimited" : r.preview_cap ?? 0}</small></td>
            </tr>)}</tbody></table></div>}
      </section>
    </section>

    <section style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 12 }}>
      <section className="panel stack" style={{ gap: 8 }}>
        <h2 style={{ margin: 0 }}>Region × Delay Performance</h2>
        {(exec?.by_region_delay?.length ?? 0) === 0 ? <p style={{ margin: 0 }}>No simulation records yet.</p>
          : <div className="scroll"><table>
            <thead><tr><th>Region</th><th>Delay</th><th>Sims</th><th>Pass</th><th>Rate</th><th>Best S</th><th>Best F</th></tr></thead>
            <tbody>{exec!.by_region_delay.map(row => <tr key={`${row.region}-${row.delay}`}>
              <td><strong>{row.region}</strong></td><td>D{row.delay}</td><td>{row.total}</td>
              <td>{row.passed}</td><td>{fmtPct(row.pass_rate)}</td>
              <td>{fmtNum(row.best_sharpe)}</td><td>{fmtNum(row.best_fitness)}</td>
            </tr>)}</tbody></table></div>}
      </section>

      <section className="panel stack" style={{ gap: 10 }}>
        <h2 style={{ margin: 0 }}>Research Funnel &amp; Quality Guards</h2>
        <div className="exec-funnel">
          {[
            ["Fields", exec?.funnel.fields ?? 0],
            ["Hypotheses", exec?.funnel.hypotheses ?? 0],
            ["Drafts", overview?.project.staged_drafts_count ?? 0],
            ["Expressions", exec?.funnel.expressions ?? 0],
            ["Simulated", exec?.funnel.simulated ?? 0],
            ["Passed", exec?.funnel.passed ?? 0],
          ].map(([label, val]) => <div key={String(label)} style={{ padding: "8px 10px", borderRadius: 6, background: "rgba(128,128,128,0.1)", minWidth: 0 }}>
            <small style={{ whiteSpace: "nowrap" }}>{label}</small>
            <div style={{ fontSize: 18, fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>{Number(val).toLocaleString()}</div>
          </div>)}
        </div>
        <div className="row wrap" style={{ gap: 12, fontSize: 13 }}>
          <span>Dead cores active: <strong>{exec?.quality.dead_cores_active ?? 0}</strong></span>
          <span>Blacklisted fields: <strong>{exec?.quality.blacklisted_fields_active ?? 0}</strong></span>
          <span>Notes: <strong>{overview?.project.notes_count ?? 0}</strong></span>
          <span>Watches: <strong>{overview?.project.watches_count ?? 0}</strong></span>
        </div>
      </section>
    </section>

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap" style={{ gap: 8 }}>
        <h2 className="grow" style={{ margin: 0 }}>Leaderboard &amp; Live Activity</h2>
        {(["passing", "recent", "agents"] as const).map(tab => <button key={tab}
          className={feedTab === tab ? "primary" : "quiet"} onClick={() => setFeedTab(tab)}>
          {tab === "passing" ? "Top Passing Alphas" : tab === "recent" ? "Recent Simulations" : "Agent Threads & Jobs"}
        </button>)}
      </div>
      {feedTab === "passing" && <div className="row wrap">
        {ranked && <TrackPills labels={topTracks} track={topTrack} counts={ranked.counts} choose={setTopTrack} />}
        <button className="quiet" onClick={() => go("portfolio", "rankings")}>Open Full Alpha Rankings →</button>
      </div>}
      {feedTab === "passing" && (ranked ? <RankedTable items={ranked[topTrack]} track={topTrack} /> : <Table
        data={(exec?.best_passing ?? []).map(r => ({
          ...r,
          scope: `${r.region} D${r.delay}`,
          sharpe_s: fmtNum(r.sharpe),
          fitness_s: fmtNum(r.fitness),
          turn_s: fmtPct(r.turnover),
          expr_short: r.expression.length > 90 ? r.expression.slice(0, 90) + "…" : r.expression,
        }))}
        columns={{ alpha_id: "Alpha", alpha_source: "Source", scope: "Scope", sharpe_s: "Sharpe", fitness_s: "Fitness", turn_s: "Turnover", expr_short: "Expression" }}
        empty="No passing alphas recorded yet." />)}
      {feedTab === "recent" && <Table
        data={rows(recent.data, "results").map(r => ({ ...r, status: r.passed === true ? "Pass" : r.passed === false ? "Fail" : null }))}
        columns={{ expr: "Expression", region: "Region", sharpe: "Sharpe", fitness: "Fitness", status: "Checks" }}
        empty="No simulation results yet." />}
      {feedTab === "agents" && <div className="stack" style={{ gap: 10 }}>
        <div><button className="quiet" onClick={() => go("alpha", "jobs")}>Open Live Job Monitor →</button></div>
        <Table
          data={(overview?.threads.recent ?? []).map(t => ({
            ...t,
            model: t.model_id || t.agent_id,
            tok: `${t.input_tokens + t.output_tokens}`,
          }))}
          columns={{ title: "Thread", model: "Model", status: "Status", tok: "Tokens" }}
          empty="No agent threads in this project yet." />
        <Card title="Active Engine Jobs" resource={jobs}>
          <Table data={(activeJobs ?? []).map(job => {
            const done = num(job.done) ?? 0, total = num(job.total) ?? 0;
            const percent = num(job.percent) ?? (total > 0 ? Math.round(100 * done / total) : 0);
            return { ...job, progress: `${percent}% · ${done}/${total}`, elapsed: formatElapsed(num(job.elapsed_ms)) };
          })} columns={{ kind: "Job", status: "Status", progress: "Progress", elapsed: "Elapsed", message: "Message" }}
            empty="No active jobs." />
        </Card>
      </div>}
    </section>

    <section className="panel">
      <h2 style={{ marginTop: 0 }}>Research Pipeline</h2>
      <div className="pipeline">{steps.map(([step, label]) =>
        <button key={step} onClick={() => go(step)}><span>{label}</span></button>)}</div>
    </section>
  </div>;
}
