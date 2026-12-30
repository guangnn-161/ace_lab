import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { post, useAction, useEvents, useResource } from "../lib/api";
import type { ActivitySnapshot, QuantJobDetail, QuantRoute, Thread } from "../lib/types";

type ActivityProps = {
  projectId?: string;
  revision: number;
  onOpenThread: (t: Thread) => void;
  onNavigate: (route: QuantRoute, section?: string) => void;
  openApprovals: () => void;
  compact?: boolean;
};

const activityEvents = ["job.updated", "mission.updated", "thread.status", "pending.created", "pending.resolved"];
const resultKeys = ["count", "passed", "failed", "alpha_ids", "inserted", "updated", "skipped", "submittable", "error"];
const filters = ["All", "Running", "Quant Jobs", "Agent Threads", "Master Runs"] as const;
type Filter = typeof filters[number];

export function formatElapsed(ms?: number | null) {
  if (ms == null || !Number.isFinite(ms)) return "—";
  const seconds = Math.max(0, ms) / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
}

const ActivityContext = createContext<ReturnType<typeof useResource<ActivitySnapshot>> | null>(null);

// One project feed serves the titlebar and both monitor layouts, even with multiple tabs mounted.
export function ActivityProvider({ projectId, revision, children }: Pick<ActivityProps, "projectId" | "revision"> & { children: ReactNode }) {
  const activity = useResource<ActivitySnapshot>(projectId ? `/projects/${encodeURIComponent(projectId)}/activity` : "", revision);
  const { refresh } = activity;
  const delay = (activity.data?.summary.active_total ?? 0) > 0 ? 1500 : 10000;
  const scheduled = useRef<number>();
  useEvents(event => {
    if (!projectId || (event.project_id && event.project_id !== projectId) || !activityEvents.includes(event.event)) return;
    // Coalesce bursts of job steps into a single snapshot request.
    if (scheduled.current === undefined) scheduled.current = window.setTimeout(() => {
      scheduled.current = undefined;
      refresh();
    }, 150);
  });
  useEffect(() => {
    if (!projectId) return;
    const timer = window.setInterval(refresh, delay);
    return () => {
      window.clearInterval(timer);
      window.clearTimeout(scheduled.current);
      scheduled.current = undefined;
    };
  }, [projectId, delay, refresh]);
  return <ActivityContext.Provider value={activity}>{children}</ActivityContext.Provider>;
}

export function JobsPill({ fallback, open, toggle }: { fallback: number; open: boolean; toggle: () => void }) {
  const activeCount = useContext(ActivityContext)?.data?.summary.active_total ?? fallback;
  return <button className={activeCount > 0 ? "pill pass" : "pill"} aria-expanded={open} aria-haspopup="dialog"
    title="Open Live Jobs & Activity Monitor" onClick={toggle}>
    {activeCount > 0 ? <><i className="dot pulse-dot" />{activeCount} active</> : "Jobs"}
  </button>;
}

function StatusBadge({ value }: { value: string }) {
  const status = value.toUpperCase();
  const tone = ["RUNNING", "COMPLETED", "DONE", "READY"].includes(status) ? "pass"
    : ["FAILED", "ERROR"].includes(status) ? "fail"
    : ["CANCELLED", "CANCELED"].includes(status) ? "" : "warn";
  return <span className={"badge " + tone}>{status === "RUNNING" && <i className="dot pulse-dot" />}{status}</span>;
}

function Progress({ percent, label }: { percent: number; label: string }) {
  const value = Math.max(0, Math.min(100, percent));
  return <div className="job-progress" role="progressbar" aria-label={label} aria-valuenow={value}>
    <div style={{ width: value + "%" }} />
  </div>;
}

function CancelButton({ path, label, refresh }: { path: string; label: string; refresh: () => void }) {
  const { run, busy, error } = useAction();
  return <>
    <button className="fail" disabled={busy} onClick={() => void run(async () => {
      const result = await post<{ cancelled?: boolean }>(path);
      refresh();
      if (result.cancelled === false) throw new Error("Job could not be cancelled. Check its latest status.");
    })}>{busy ? "Stopping…" : label}</button>
    {error && <span role="alert">{error}</span>}
  </>;
}

function JobCard({ job, refresh }: { job: QuantJobDetail; refresh: () => void }) {
  const summary: Record<string, unknown> = { ...job.result_summary, ...(job.error && { error: job.error }) };
  const keys = resultKeys.filter(key => summary[key] != null && summary[key] !== "");
  return <article className="job-card stack">
    <div className="row wrap">
      <span className="badge">{job.kind}</span>
      <code className="grow" title={job.id}>{job.id.slice(0, 10)}</code>
      <StatusBadge value={job.status} />
    </div>
    <Progress percent={job.percent} label={job.kind} />
    <div className="row wrap job-metrics">
      <strong>{job.percent}% · {job.done}/{job.total}</strong>
      <span>Elapsed {formatElapsed(job.elapsed_ms)}</span>
      <span>ETA {formatElapsed(job.eta_seconds == null ? null : job.eta_seconds * 1000)}</span>
    </div>
    <div className="row wrap">
      <p className="grow">{job.message}</p>
      {["QUEUED", "RUNNING"].includes(job.status.toUpperCase()) &&
        <CancelButton path={`/jobs/${encodeURIComponent(job.id)}/cancel`} label="Cancel Job" refresh={refresh} />}
    </div>
    {keys.length > 0 && <div className="row wrap">
      <small>Result Summary</small>
      {keys.map(key => {
        const value = summary[key];
        return <span key={key} className={key === "error" ? "badge fail" : "badge"}>
          {key} {Array.isArray(value) ? value.join(", ") : String(value)}
        </span>;
      })}
    </div>}
    <details className="job-log">
      <summary>Live Step Log ({job.logs.length})</summary>
      <div>{job.logs.map((entry, i) => <div key={entry.at + "-" + i} className="row wrap">
        <time>{new Date(entry.at * 1000).toLocaleTimeString()}</time>
        <span className={entry.level === "error" ? "fail" : entry.level}>{entry.level}</span>
        <span className="grow">{entry.message}</span>
        <code>{entry.done}/{entry.total}</code>
      </div>)}</div>
    </details>
  </article>;
}

export function LiveActivityBoard(props: ActivityProps) {
  const { projectId, revision, compact, onOpenThread, onNavigate, openApprovals } = props;
  const activity = useContext(ActivityContext);
  const [filter, setFilter] = useState<Filter>("All");
  if (!projectId) return <p>Select a project to see its activity.</p>;
  if (!activity) return <ActivityProvider projectId={projectId} revision={revision}>
    <LiveActivityBoard {...props} />
  </ActivityProvider>;
  const { data, error, refresh } = activity;
  if (error) return <div role="alert">{error} <button onClick={refresh}>Retry</button></div>;
  if (!data) return <p role="status">Loading activity…</p>;

  const { summary, quant_jobs, agent_threads, master_runs } = data;
  const activeJobs = quant_jobs.filter(j => ["QUEUED", "RUNNING", "PENDING", "CANCELLING"].includes(j.status.toUpperCase()));
  const activeThreads = agent_threads.filter(t => t.status === "running");
  const activeRuns = master_runs.filter(r => ["RUNNING", "DRAINING"].includes(r.state.toUpperCase()));
  const counts = {
    Running: activeJobs.length + activeThreads.length + activeRuns.length,
    "Quant Jobs": quant_jobs.length, "Agent Threads": agent_threads.length, "Master Runs": master_runs.length,
  };
  const jobs = filter === "Running" ? activeJobs : filter === "All" || filter === "Quant Jobs" ? quant_jobs : [];
  const threads = filter === "Running" ? activeThreads : filter === "All" || filter === "Agent Threads" ? agent_threads : [];
  const runs = filter === "Running" ? activeRuns : filter === "All" || filter === "Master Runs" ? master_runs : [];

  return <div className="activity-board stack">
    {!compact && <header className="row wrap">
      <h1 className="grow">Live Jobs &amp; Activity</h1>
      <button onClick={refresh}>Refresh</button>
    </header>}
    <section className="activity-kpis" aria-label="Activity summary">
      <div><small>Active Quant Jobs</small><strong>{summary.active_quant_jobs}</strong></div>
      <div><small>Running Agents</small><strong>{summary.running_threads}</strong></div>
      <div><small>Active Missions</small><strong>{summary.active_missions}</strong></div>
      <button onClick={openApprovals}><small>Waiting Approvals</small><strong className="warn">{summary.waiting_approvals} →</strong></button>
      <div><small>Completed 24h</small><strong className="pass">{summary.completed_24h}</strong></div>
      <div><small>Failed 24h</small><strong className={summary.failed_24h ? "fail" : ""}>{summary.failed_24h}</strong></div>
    </section>
    <div className="activity-filters row wrap" role="group" aria-label="Filter activity">
      {filters.map(name => <button key={name} aria-pressed={filter === name} onClick={() => setFilter(name)}>
        {name === "All" ? name : `${name} (${counts[name]})`}
      </button>)}
    </div>
    {!jobs.length && !threads.length && !runs.length && <p className="panel">No activity for this filter.</p>}
    {jobs.length > 0 && <section className="stack">
      <h2>Quant Jobs</h2>
      {jobs.map(job => <JobCard key={job.id} job={job} refresh={refresh} />)}
    </section>}
    {threads.length > 0 && <section className="stack">
      <h2>Agent Threads</h2>
      {threads.map(t => <article className="job-card stack" key={t.id}>
        <div className="row wrap"><strong className="grow">{t.title}</strong><StatusBadge value={t.status} /></div>
        <div className="row wrap job-metrics">
          <code>{t.agent_id}{t.model_id && " / " + t.model_id}</code>
          <span>{t.tool_calls_count} tool calls</span>
          {t.last_tool && <code className="tool-chip">{t.last_tool}</code>}
          <span>{t.tokens_total.toLocaleString()} tokens</span><span>Elapsed {formatElapsed(t.elapsed_ms)}</span>
        </div>
        <div className="row wrap">
          <button onClick={() => onOpenThread(t)}>Open Thread</button>
          {t.status === "running" && <CancelButton path={`/threads/${encodeURIComponent(t.id)}/cancel`} label="Stop" refresh={refresh} />}
        </div>
      </article>)}
    </section>}
    {runs.length > 0 && <section className="stack">
      <h2>Master Runs</h2>
      {runs.map(r => <article className="job-card stack" key={r.kind + r.id}>
        <div className="row wrap">
          <span className="badge">{r.kind.toUpperCase()}</span>
          <code className="grow">{r.id}</code><StatusBadge value={r.state} />
        </div>
        <div className="row wrap">
          <span className="grow">Strategy {r.strategy_id}</span>
          <code>Send {r.send_used}/{r.send_cap}</code>
          <button onClick={() => onNavigate(r.kind === "super" ? "super" : "master")}>Open →</button>
        </div>
        <Progress percent={r.send_cap > 0 ? 100 * r.send_used / r.send_cap : 0} label="Send budget" />
      </article>)}
    </section>}
  </div>;
}

export function LiveJobsDrawer({ open, onClose, ...props }: ActivityProps & { open: boolean; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const node = dialog.current;
    if (!open || !node) return;
    node.showModal();
    return () => node.close();
  }, [open]);
  if (!open) return null;
  return <dialog ref={dialog} className="jobs-backdrop" aria-label="Live Jobs & Activity" onCancel={onClose}
    onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <aside className="jobs-drawer">
      <header className="row wrap">
        <h2 className="grow">Live Jobs &amp; Activity</h2>
        <button onClick={() => { onClose(); props.onNavigate("alpha", "jobs"); }}>Full view →</button>
        <button className="icon" aria-label="Close jobs drawer" onClick={onClose}>×</button>
      </header>
      <LiveActivityBoard {...props} compact
        onOpenThread={t => { onClose(); props.onOpenThread(t); }}
        onNavigate={(route, section) => { onClose(); props.onNavigate(route, section); }}
        openApprovals={() => { onClose(); props.openApprovals(); }} />
    </aside>
  </dialog>;
}
