import { useContext, useEffect, useMemo, useRef, useState } from "react";
import { SessionContext, SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { draft, num, object, rows, scopeLabel, str, studioPost, type Row } from "../../lib/studioApi";
import { Badge, display, Feedback, metric, Table, useStudio, useTask, type QuantProps } from "./shared";
import { ResultDetail } from "./ResultDetail";

const columns = { expr: "Expression", region: "Region", sharpe: "Sharpe", fitness: "Fitness",
  turnover: "Turnover", margin: "Margin", returns: "Returns", drawdown: "Drawdown", passed: "Checks" };
const finished = ["done", "cancelled", "failed", "error", "completed", "canceled", "interrupted"];

const limits = [300, 1000, 2500, 5000, 10000];

function Analytics({ results, limit, setLimit, total, ...props }: QuantProps & {
  results: ReturnType<typeof useStudio>; limit: number; setLimit: (limit: number) => void; total?: number;
}) {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [sort, setSort] = useState({ key: "", direction: -1 });
  const [selection, select] = useState<Row>();
  const drawer = useRef<HTMLDivElement>(null);
  useEffect(() => { if (selection) drawer.current?.scrollIntoView({ block: "nearest" }); }, [selection]);
  const loaded = useMemo(() => rows(results.data, "results"), [results.data]);
  const nextLimit = limits.find(n => n > limit);
  const list = useMemo(() => {
    const query = search.trim().toLowerCase();
    const matches = loaded.filter(r =>
      (!status || r.passed === (status === "pass")) &&
      (!query || [r.expr, r.region, r.alpha_id].some(v => str(v).toLowerCase().includes(query))));
    if (!sort.key) return matches;
    return matches.sort((a, b) => {
      const x = a[sort.key], y = b[sort.key];
      if (x == null || y == null) return Number(x == null) - Number(y == null);
      return sort.direction * (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y)));
    });
  }, [loaded, search, status, sort]);
  function choose(r?: Row) {
    select(r);
    void props.update(() => ({ active_alpha_id: str(r?.alpha_id) || null }));
  }
  return <>
    <div className="row wrap">
      <input className="grow" aria-label="Search results" type="search" placeholder="Search expression, alpha or region"
        value={search} onChange={e => setSearch(e.target.value)} />
      <select aria-label="Check status" value={status} onChange={e => setStatus(e.target.value)}>
        <option value="">All checks</option><option value="pass">Pass</option><option value="fail">Fail</option>
      </select>
      <select aria-label="Result limit" value={limit} onChange={e => setLimit(Number(e.target.value))}>
        {limits.map(n => <option key={n} value={n}>{n}</option>)}
      </select>
      <button onClick={results.refresh}>Refresh</button>
    </div>
    <Feedback resource={results} />
    {results.data !== undefined && <div className="row wrap">
      <p role="status">Showing {list.length} sorted / {loaded.length} loaded of {total ?? "—"} total</p>
      {total !== undefined && loaded.length < total && nextLimit !== undefined &&
        <button onClick={() => setLimit(nextLimit)}>Load more</button>}
    </div>}
    {results.data !== undefined && (!list.length ? <p>No results match these filters.</p> :
      <div className="scroll ledger"><table><thead><tr>
        {Object.entries(columns).map(([k, label], i) => <th key={k} className={i > 1 ? "numeric" : ""}
          aria-sort={sort.key === k ? sort.direction === 1 ? "ascending" : "descending" : "none"}>
          <button className="quiet" onClick={() => setSort({ key: k, direction: k === sort.key ? -sort.direction : -1 })}>
            {label}{sort.key === k ? sort.direction === 1 ? " ↑" : " ↓" : ""}</button></th>)}
      </tr></thead><tbody>{list.map((r, i) => <tr key={i} className="clickable" onClick={() => choose(r)}
        data-selected={!!selection && selection.record_id === r.record_id && selection.alpha_id === r.alpha_id}>
        <td><button className="quiet result-expr" title={str(r.expr)}>{display(r.expr)}</button></td>
        <td>{display(r.region)}</td>
        {["sharpe", "fitness", "turnover", "margin", "returns", "drawdown"].map(k =>
          <td key={k} className="numeric">{metric(r[k], ["turnover", "returns", "drawdown"].includes(k))}</td>)}
        <td className="numeric"><Badge value={r.passed === true ? "Pass" : r.passed === false ? "Fail" : null} /></td>
      </tr>)}</tbody></table></div>)}
    {results.data !== undefined && selection && <div ref={drawer}><ResultDetail {...props} key={str(selection.alpha_id) + str(selection.record_id)}
      row={selection} close={() => choose()} /></div>}
  </>;
}

type Props = QuantProps & { section?: string; refreshJobs: () => void; active: boolean; activeJobs?: Row[] };
export function SimulateRescueView({ section, active, refreshJobs, activeJobs, ...props }: Props) {
  const { ctx, update } = props;
  const { revision } = useContext(SessionContext);
  const { instrument, region, delay, universe, neutralization, decay, truncation, draft_expressions: drafts } = ctx;
  const [input, setInput] = useState("");
  const [jobId, setJobId] = useState("");
  const request = useRef<{ key: string; id: string }>();
  const [guard, setGuard] = useState<{ key: string; data: unknown }>();
  const task = useTask();
  const summary = useStudio("analytics/summary");
  const [limit, setLimit] = useState(1000);
  const results = useStudio("analytics/results?limit=" + limit);
  const job = useStudio(jobId ? "simulate/jobs/" + encodeURIComponent(jobId) : "");
  const status = str(object(job.data).status);
  const running = !!jobId && !finished.includes(status);
  const top = useRef<HTMLHeadingElement>(null);
  const analytics = useRef<HTMLElement>(null);
  const settings = { instrument, region, delay, universe, neutralization, decay, truncation, test_period: "P0Y0M0D",
    pasteurization: "ON", unit_handling: "VERIFY", nan_handling: "OFF", max_trade: "OFF", visualization: false, language: "FASTEXPR" };
  const key = JSON.stringify([settings, drafts.map(d => [d.id, d.expression])]);
  useEffect(() => {
    if (active && section) (section === "results" ? analytics : top).current?.scrollIntoView({ block: "start" });
  }, [active, section]);
  useEffect(() => {
    if (!jobId || !job.data || job.error) return;
    if (!running) { results.refresh(); summary.refresh(); refreshJobs(); return; }
    const timer = window.setTimeout(job.refresh, 2500);
    return () => window.clearTimeout(timer);
  }, [jobId, job.data, job.error, running]);
  function check() {
    void task.run(async () => {
      const data = await studioPost("quality-guards/preflight", { request_id: crypto.randomUUID(), region,
        candidates: drafts.map(d => ({ candidate_id: d.id, expression: d.expression, settings })) });
      setGuard({ key, data });
    });
  }
  function run() {
    void task.run(async () => {
      // A lost response may still have started a job. Replay the same intent until acknowledged.
      if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID() };
      const payload = { request_id: request.current.id, batches: [{ label: scopeLabel(ctx),
        expressions: drafts.map(d => d.expression), settings: {
          instrument, region, delay, universes: [universe], neutralizations: [neutralization],
          decay, truncation, test_period: settings.test_period,
        } }] };
      const id = str(object(await studioPost("simulate/batch", payload)).job_id);
      if (!id) throw new Error("The engine returned no job ID. Check Active Jobs before retrying.");
      request.current = undefined;
      setJobId(id);
      refreshJobs();
    });
  }
  const stats = object(summary.data);
  return <div className="stack quant">
    <header><small>Execution</small><h1 ref={top}>Simulate &amp; Rescue</h1></header>
    <section className="panel stack">
      <h2>Staged batch queue <span className="count">{drafts.length}</span></h2>
      <code>{scopeLabel(ctx)} · Decay {decay} · Truncation {truncation}</code>
      <form className="row" onSubmit={async e => {
        e.preventDefault();
        if (input.trim() && await update(c => ({ draft_expressions: [...c.draft_expressions, draft(input, "user")] }))) setInput("");
      }}>
        <input className="grow expression" aria-label="Add expression" placeholder="Add FastExpr" maxLength={4000}
          value={input} onChange={e => setInput(e.target.value)} />
        <button disabled={!input.trim()}>Add</button>
      </form>
      <div className="scroll queue">
        {!drafts.length && <p>Add an expression or stage drafts in Alpha Lab.</p>}
        {drafts.map(d => <div className="line row" key={d.id}><code className="grow">{d.expression}</code>
          <button onClick={() => update(c => ({ draft_expressions: c.draft_expressions.filter(item => item.id !== d.id) }))}>Remove</button>
        </div>)}
      </div>
      <div className="row wrap">
        <button disabled={task.busy || !drafts.length} onClick={check}>Preflight Guards</button>
        <button className="primary" disabled={task.busy || running || !drafts.length} onClick={run}>Run Simulation</button>
        {task.busy && <span role="status">Working…</span>}
      </div>
      <SessionRequiredBanner error={task.error} />
      {!running && activeJobs?.filter(r => r.kind === "batch-queue" && str(r.id) && r.id !== jobId).map(r =>
        <button key={str(r.id)} onClick={() => setJobId(str(r.id))}>Monitor active engine batch · {str(r.id)}</button>)}
      {guard?.key === key && <Table data={rows(guard.data, "results").map(r => ({ ...r,
        findings: [...rows(r, "reasons"), ...rows(r, "warnings")].map(issue => issue.message) }))}
        columns={{ expression: "Expression", status: "Guard", findings: "Findings" }} />}
      {jobId && <>
        <Feedback resource={job} />
        <div className="row wrap"><Badge value={status} /><code>{jobId}</code>
          <span>{metric(object(job.data).done)} / {metric(object(job.data).total)}</span>
          {running && <button disabled={task.busy} onClick={() => task.run(async () => {
            const reply = object(await studioPost("simulate/jobs/" + encodeURIComponent(jobId) + "/cancel"));
            job.refresh();
            if (reply.cancelled !== true) throw new Error("Cancellation was not accepted. Check job status.");
          })}>Cancel</button>}
        </div>
        <p>{str(object(job.data).error) || str(object(job.data).message)}</p>
      </>}
    </section>
    <section ref={analytics} className="panel stack">
      <div className="row wrap"><h2 className="grow">Results Analytics</h2>
        <code>Engine · {metric(stats.passed)} passing / {metric(stats.total)} simulated</code></div>
      <Feedback resource={summary} />
      <Analytics key={revision} {...props} results={results} limit={limit} setLimit={setLimit}
        total={num(object(results.data).total) ?? num(stats.total)} />
    </section>
  </div>;
}
