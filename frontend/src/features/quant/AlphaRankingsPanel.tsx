import { useContext, useEffect, useRef, useState } from "react";
import { SessionContext, SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { SubmissionStatus } from "../../lib/submission";
import { alphaDatabasePath, draft, object, str, StudioError, studioFetch, studioJobResult, studioPost, type Row } from "../../lib/studioApi";
import type { AlphaPage, AlphaRankingsResponse, DataOptionsResponse, RankedAlpha, RankedAlphaVariant } from "../../lib/types";
import { AlphaDetail, EvidenceBadge } from "./ResultDetail";
import { Card, display, metric, useStudio, type QuantProps } from "./shared";

type Track = RankedAlpha["track"];
const tracks = { POWER_POOL: "Power Pool", REGULAR: "Regular", ATOM: "Atom (est.)", SUPER: "SuperAlphas" };
const components = ["margin", "turnover", "quality", "parsimony", "readiness"] as const;

type Action = "Sync Unsubmitted" | "Corr & PnL" | "Incremental Sync";
function jobSummary(action: Action, result: Row) {
  if (action === "Incremental Sync") {
    const skipped = Array.isArray(result.unsupported) && result.unsupported.length ? " · Unsupported filters " + result.unsupported.join(", ") : "";
    return `Synced ${display(result.count)} alphas${skipped}`;
  }
  if (action === "Sync Unsubmitted") {
    return ["fetched", "inserted", "updated", "skipped"].map(k => `${k} ${display(result[k])}`).join(" · ");
  }
  const summary = object(result.summary);
  return ["Corr & PnL job done", result.count != null && `${result.count} checked`,
    summary.complete != null && `${summary.complete} complete`,
    summary.failed_alphas != null && `${summary.failed_alphas} failed`].filter(Boolean).join(" · ");
}

function useRankingJob(refresh: () => void) {
  const { revision } = useContext(SessionContext);
  const active = useRef<AbortController>();
  const [state, setState] = useState<{ busy?: boolean; message?: string; error?: unknown }>({});
  useEffect(() => {
    setState({});
    return () => { active.current?.abort(); active.current = undefined; };
  }, [revision]);

  async function start(action: Action, post: () => Promise<unknown>) {
    if (active.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    active.current = controller;
    setState({ busy: true, message: action + " · starting…" });
    let timer: number;
    const timeout = window.setTimeout(() => {
      fail(new Error("Stopped tracking after 10 minutes. Check the job before retrying."));
    }, 600_000);
    signal.addEventListener("abort", () => { window.clearTimeout(timer); window.clearTimeout(timeout); });
    function stop() {
      controller.abort();
      active.current = undefined;
    }
    function fail(error: unknown) {
      if (signal.aborted) return;
      stop();
      // My Alphas reports an unconfirmed BRAIN session as a 409 with a plain-text detail.
      if (error instanceof StudioError && (error.status === 401 ||
        (error.status === 409 && /BRAIN session/i.test(error.message)))) {
        error = new StudioError("SESSION_REQUIRED", error.status, error.message);
      }
      setState({ error });
    }
    async function poll(jobId: string) {
      try {
        const job = await studioFetch<Row>("analytics/jobs/" + encodeURIComponent(jobId), { signal });
        if (signal.aborted) return;
        const status = str(job.status).toLowerCase();
        const result = studioJobResult(job);
        if (result.error_code === "WAITING_AUTH" || job.error === "SessionExpired") {
          refresh();
          fail(new StudioError("WAITING_AUTH", 0, "Sign in to resume from the last saved page."));
        } else if (status === "queued" || status === "running") {
          setState({ busy: true, message: [action, job.status, str(job.message),
            job.total && `${job.done ?? 0}/${job.total}`].filter(Boolean).join(" · ") });
          timer = window.setTimeout(() => poll(jobId), 1500);
        } else if (status === "done" || status === "completed") {
          stop();
          setState({ message: jobSummary(action, result) });
          refresh();
        } else if (status === "cancelled") {
          stop();
          setState({ message: action + " cancelled." });
        } else {
          const error = object(job.error);
          const message = str(error.message) || str(job.error) || str(job.message) || "Unexpected job status.";
          fail(new StudioError(str(error.code) || str(job.code) || str(job.error) || "job_error", 0, message));
        }
      } catch (error) { fail(error); }
    }
    try {
      const jobId = str(object(await post()).job_id);
      if (signal.aborted) return;
      if (!jobId) throw new Error("Missing job ID. Check the operation before retrying.");
      timer = window.setTimeout(() => poll(jobId), 1500);
    } catch (error) { fail(error); }
  }
  return { ...state, start };
}

export function TrackPills<T extends Track>({ labels, track, counts, choose }: {
  labels: Record<T, string>; track: T; counts?: Record<string, number>; choose: (track: T) => void;
}) {
  return <div className="row wrap track-pills" role="group" aria-label="Ranking track">
    {(Object.keys(labels) as T[]).map(key => <button key={key} aria-pressed={key === track}
      onClick={() => choose(key)}>{labels[key]} <span className="count">{metric(counts?.[key])}</span></button>)}
  </div>;
}

function ScoreCells({ row, reasons }: { row: RankedAlphaVariant; reasons?: string[] }) {
  return <>
    <td><span className={"grade-badge grade-" + row.grade}>{row.grade}</span></td>
    <td className="numeric"><strong>{metric(row.h_score)}</strong></td>
    <td><span className={"readiness-badge readiness-" + row.readiness}
      title={reasons?.join(" · ") || row.readiness}>{row.readiness}</span></td>
  </>;
}

function Metrics({ row }: { row: RankedAlphaVariant }) {
  return <>
    <td className="numeric">{metric(row.margin_bps)}</td><td className="numeric">{metric(row.turnover, true)}</td>
    <td className="numeric">{metric(row.sharpe)}</td><td className="numeric">{metric(row.fitness)}</td>
  </>;
}

const scoreHeaders = <><th>Grade</th><th className="numeric">H-Score</th><th>Readiness</th></>;
const metricHeaders = <><th className="numeric">Margin (bps)</th><th className="numeric">Turnover</th>
  <th className="numeric">Sharpe</th><th className="numeric">Fitness</th></>;

export function RankedTable({ items, track, selected, toggle }: {
  items: RankedAlpha[]; track: Track; selected?: RankedAlpha; toggle?: (row: RankedAlpha) => void;
}) {
  const pool = track === "POWER_POOL";
  const rows = items.filter(row => row.track === track);
  if (!rows.length) return <p>No passing alphas for this track and filter selection.</p>;
  return <div className="scroll ledger nowrap-table rankings-table"><table>
    <thead><tr>
      {toggle && <th>Rank</th>}{scoreHeaders}<th>{toggle ? "Alpha ID" : "Alpha"}</th><th>Scope</th>{metricHeaders}
      {toggle && <><th className="numeric">Ops/PP</th><th title="Self / Production" className="numeric">Corr S / P</th>
        {pool && <th className="numeric" title="Power Pool correlation">PP</th>}<th>Cluster</th></>}
      <th>Expression</th>
    </tr></thead>
    <tbody>{rows.map((row, i) => <tr key={row.id} data-selected={selected === row}
      className={toggle && "clickable"} onClick={toggle && (() => toggle(row))}>
      {toggle && <td><button className="quiet" aria-expanded={selected === row}
        aria-label={"Details for " + row.alpha_id}>{selected === row ? "▾" : "▸"} {i + 1}</button></td>}
      <ScoreCells row={row} reasons={row.readiness_reasons} />
      <td>{display(row.alpha_id)}</td><td>{row.region} D{row.delay}</td><Metrics row={row} />
      {toggle && <>
        <td className="numeric">{row.operators_pp != null && metric(row.operators_pp) + "/"}{metric(row.n_ops)}</td>
        <td className="numeric">{metric(row.self_corr)} / {metric(row.prod_corr)}</td>
        {pool && <td className="numeric">{metric(row.powerpool_corr)}</td>}
        <td>{row.cluster_size > 1 ? "+" + (row.cluster_size - 1) : "—"}</td>
      </>}
      <td className="result-expr" title={row.expression}>{row.expression}</td>
    </tr>)}</tbody>
  </table></div>;
}

function RankingDrawer({ row, weights, update, go, ask, close, busy, check }: Pick<QuantProps, "update" | "go" | "ask"> & {
  row: RankedAlpha; weights: RankedAlpha["scores"]; close: () => void;
  busy?: boolean; check: (ids: string[]) => void;
}) {
  const [notice, setNotice] = useState("");
  const drawer = useRef<HTMLElement>(null);
  useEffect(() => { drawer.current?.scrollIntoView({ block: "nearest" }); }, []);
  async function openLab() {
    const saved = await update(ctx => ({
      active_alpha_id: row.alpha_id,
      draft_expressions: ctx.draft_expressions.some(d => d.expression === row.expression)
        ? ctx.draft_expressions : [...ctx.draft_expressions, draft(row.expression, "user")],
    }));
    if (saved) go("alpha", "expression");
  }
  async function copy() {
    try { await navigator.clipboard.writeText(row.expression); setNotice("Expression copied."); }
    catch { setNotice("Clipboard unavailable. Select the expression above to copy it."); }
  }
  return <section ref={drawer} className="stack rankings-drawer">
    <div className="row"><h2 className="grow">{row.alpha_id} · {row.track} · H-Score {row.h_score}</h2>
      <button className="quiet" onClick={close}>Close</button></div>
    <pre>{row.expression}</pre>
    <div className="score-breakdown">
      <div><small>Component</small><small>Weight</small><span /><small className="numeric">Score</small></div>
      {components.map(key => <div key={key}>
        <span>{key}</span><span className="numeric">{metric(weights[key], true)}</span>
        <div className="score-bar"><div style={{ width: row.scores[key] + "%" }} /></div>
        <strong className="numeric">{row.scores[key].toFixed(2)}</strong>
      </div>)}
    </div>
    <p><strong>{row.readiness}</strong> · {row.readiness_reasons.join(" · ") || "No readiness issues reported."}
      {row.readiness === "CONFLICT" && " H-Score capped at 45 (grade C)."}</p>
    <p>PP budget {row.pp_budget_ok ? "met" : "unmet"} · {metric(row.operators_pp)} operators · {metric(row.n_fields)} fields
      {" · Single dataset " + display(row.single_dataset)}{row.issues.length > 0 && " · " + row.issues.join(" · ")}</p>
    {row.track === "ATOM" && row.atom_estimated && <p className="warn">Atom eligibility is estimated. Verify single-dataset eligibility manually.</p>}
    {row.variants.length > 0 && <>
      <strong>Cluster variants · {row.variants.length} of {row.cluster_size - 1} alternatives</strong>
      <div className="scroll ledger nowrap-table"><table>
        <thead><tr><th>Alpha</th>{scoreHeaders}{metricHeaders}<th>Expression</th></tr></thead>
        <tbody>{row.variants.map((v, i) => <tr key={i}>
          <td>{v.alpha_id}</td><ScoreCells row={v} /><Metrics row={v} />
          <td className="result-expr" title={v.expression}>{v.expression}</td>
        </tr>)}</tbody>
      </table></div>
    </>}
    <div className="row wrap">
      <button type="button" disabled={busy || !row.alpha_id} onClick={() => check([row.alpha_id])}>Refresh Corr &amp; PnL</button>
      <button onClick={copy}>Copy Expr</button>
      <button onClick={openLab} title="Save to Staged Drafts and open Expression Lab">Open Alpha Lab</button>
      <a href={`https://platform.worldquantbrain.com/alpha/${encodeURIComponent(row.alpha_id)}`} target="_blank" rel="noreferrer">Open on BRAIN</a>
      <button disabled={row.track === "SUPER" || !row.alpha_id} title={row.track === "SUPER" ? "Submission Hub supports REGULAR, POWER_POOL and ATOM." : undefined}
        onClick={() => ask(`Prepare ${row.alpha_id} (${row.track}, ${row.region} D${row.delay}) for human review.
Check ace_lab_alpha_dossier and ace_lab_hub_overview. Verify correlations, applicable PP budget, description and eligibility.
Report blockers or missing evidence. If ready, propose staging with ace_lab_hub_propose_stage in Approvals and wait for a human. Do not submit.`)}>Ask Agent Prepare Submit</button>
      <button onClick={() => ask(`Audit ${row.alpha_id} on ${row.track} (${row.region} D${row.delay}) for human review only. Do not submit.
H-Score ${row.h_score}, components ${JSON.stringify(row.scores)}, weights ${JSON.stringify(weights)}.
Readiness ${row.readiness} ${row.readiness_reasons.join(", ")}. Expression: ${row.expression}`)}>Ask Agent Audit</button>
    </div>
    {notice && <output>{notice}</output>}
  </section>;
}

const filters = {
  status: ["UNSUBMITTED", "SUBMITTED", "ACTIVE"], alpha_type: ["REGULAR", "SUPER"],
  delay: ["0", "1"], freshness: ["official", "cached", "stale"],
  check_result: ["PASS", "FAIL", "PENDING", "ERROR", "WARNING"],
};
const sorts = { updated_at: "Updated", created_at: "Created", evidence_at: "Evidence date", alpha_id: "ID",
  sharpe: "Sharpe", fitness: "Fitness", turnover: "Turnover", margin: "Margin", self_corr: "Self corr",
  prod_corr: "Prod corr", powerpool_corr: "Power Pool corr", theme_multiplier: "Multiplier" };
const pageSize = 50;

export function AlphaDatabase() {
  const [query, setQuery] = useState<Record<string, string>>({});
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState("");
  const resource = useStudio(alphaDatabasePath(query, offset, pageSize));
  const page = resource.data as AlphaPage | undefined;
  const job = useRankingJob(() => { setSelected(""); resource.refresh(); });
  function change(name: string, value: string) {
    setQuery(prev => ({ ...prev, [name]: value }));
    move(0);
  }
  function move(next: number) {
    setOffset(next);
    setSelected("");
  }
  const legacy = query.legacy === "true";
  return <>
    <div className="rankings-actions">
      <input type="search" className="grow" aria-label="Search Alpha Database"
        placeholder="Find an ID, formula, selection, combo, field, dataset or theme"
        value={query.search ?? ""} onChange={e => change("search", e.target.value)} />
      <select aria-label="Database scope" value={query.legacy ?? ""} onChange={e => change("legacy", e.target.value)}>
        <option value="">Current account</option><option value="true">Unscoped legacy snapshots</option>
      </select>
      <button disabled={job.busy || legacy} onClick={() => void job.start("Incremental Sync",
        () => studioPost("my-alphas/sync-incremental"))}>Incremental Sync</button>
      <span role="status" data-busy={job.busy}>{job.message}</span>
      <SessionRequiredBanner error={job.error} />
    </div>
    <div className="row wrap ranking-filters">
      {Object.entries(filters).map(([name, options]) => <label key={name}>
        {({ status: "Status", alpha_type: "Type", delay: "Delay", freshness: "Freshness", check_result: "Check" } as Record<string,string>)[name]}
        <select value={query[name] ?? ""} onChange={e => change(name, e.target.value)}>
          <option value="">All</option>{options.map(value => <option key={value} value={value}>{value.toUpperCase()}</option>)}
        </select></label>)}
      {["Region", "Universe", "Dataset", "Field", "Theme"].map(label => <label key={label}>{label}
        <input size={10} value={query[label.toLowerCase()] ?? ""} placeholder="Any"
          onChange={e => change(label.toLowerCase(), e.target.value)} /></label>)}
      <button className="quiet" onClick={() => { setQuery({ legacy: query.legacy ?? "" }); move(0); }}>Clear filters</button>
    </div>
    <div className="row wrap ranking-filters">
      <label>Sort by<select value={query.sort_by ?? "updated_at"} onChange={e => change("sort_by", e.target.value)}>
        {Object.entries(sorts).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
      <select aria-label="Sort direction" value={query.sort_dir ?? "desc"} onChange={e => change("sort_dir", e.target.value)}>
        <option value="desc">Descending</option><option value="asc">Ascending</option>
      </select>
      <span className="grow" role="status">{page && (page.total ? `${offset + 1}–${offset + page.items.length} of ${page.total.toLocaleString()}` : "0 results")}</span>
      <button disabled={!offset} onClick={() => move(offset - pageSize)}>Previous</button>
      <button disabled={!page || offset + pageSize >= page.total} onClick={() => move(offset + pageSize)}>Next</button>
    </div>
    <Card title={legacy ? "Legacy snapshots · no account assigned" : "Local alphas"} resource={resource}>
      {page && (page.items.length ? <div className="scroll ledger nowrap-table rankings-table"><table>
        <thead><tr>{["Alpha ID", "Status", "Type", "Scope", "Freshness", "Checks", "Sharpe", "Fitness", "Expression"]
          .map(label => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>{page.items.map(r => <tr key={r.alpha_id} className="clickable" data-selected={selected === r.alpha_id}
          onClick={() => setSelected(selected === r.alpha_id ? "" : r.alpha_id)}>
          <td><button className="quiet" aria-expanded={selected === r.alpha_id}>{r.alpha_id}</button></td>
          <td>{r.status}</td><td>{r.alpha_type}</td><td>{display(r.region)} D{display(r.delay)} · {display(r.universe)}</td>
          <td><EvidenceBadge value={r.freshness} /></td>
          <td>{(["pending", "error", "fail", "warning", "pass"] as const).map(k =>
            r[`n_${k}`] > 0 && <EvidenceBadge key={k} value={k} count={r[`n_${k}`]} />)}
            {!r.n_pending && !r.n_error && !r.n_fail && !r.n_pass && !r.n_warning && "—"}</td>
          <td className="numeric">{metric(r.sharpe)}</td><td className="numeric">{metric(r.fitness)}</td>
          <td className="result-expr">{display(r.formula)}</td>
        </tr>)}</tbody>
      </table></div> : <p>{legacy ? "No matching legacy snapshots." : "No matches. Clear filters or run Incremental Sync."}</p>)}
    </Card>
    {selected && page?.items.some(r => r.alpha_id === selected) &&
      <AlphaDetail key={selected} id={selected} legacy={legacy} close={() => setSelected("")} />}
  </>;
}

export function AlphaRankingsPanel({ ctx, update, go, ask }: QuantProps) {
  const submitStatus = useContext(SubmissionStatus);
  const [track, setTrack] = useState<Track>("POWER_POOL");
  const [preset, setPreset] = useState("h_margin_turn");
  const [region, setRegion] = useState("");
  const [delay, setDelay] = useState("");
  const [readiness, setReadiness] = useState("");
  const [dedupe, setDedupe] = useState(true);
  const [conflicts, setConflicts] = useState(true);
  const [selected, setSelected] = useState<RankedAlpha>();
  const query = new URLSearchParams({ track, preset, dedupe_clusters: String(dedupe),
    include_conflicts: String(conflicts), limit: "100" });
  if (region) query.set("region", region);
  if (delay) query.set("delay", delay);
  if (readiness) query.set("readiness", readiness);
  const resource = useStudio("analytics/rankings?" + query);
  const data = resource.data as AlphaRankingsResponse | undefined;
  const options = useStudio("data/options").data as DataOptionsResponse | undefined;
  const regions = new Set([...(data?.available_regions ?? []), ...(options?.records ?? []).map(r => r.region),
    ctx.region, region]);
  const top10NeedsCorr = (data?.items ?? []).filter(r => r.track === track && r.readiness === "NEEDS_CORR" && r.alpha_id)
    .slice(0, 10).map(r => r.alpha_id);
  const job = useRankingJob(resource.refresh);
  function sync() {
    void job.start("Sync Unsubmitted", () => studioPost("my-alphas/sync-unsubmitted", {
      region: region || null, delay: delay ? Number(delay) : null, days: 90, limit: 500, passed_only: true,
    }));
  }
  function check(ids: string[]) {
    void job.start("Corr & PnL", () => studioPost("analytics/evidence", {
      alpha_ids: ids, threshold: 0.7, include_pnl: true,
    }));
  }
  return <>
    <div className="human" role="note">{submitStatus} · Power Pool isolated from Regular/ATOM/SuperAlphas</div>
    <TrackPills labels={tracks} track={track} counts={data?.track_counts} choose={setTrack} />
    <div className="row wrap ranking-filters">
      <label>Preset<select value={preset} onChange={e => setPreset(e.target.value)}>
        <option value="h_margin_turn">H-Score Margin+Turn</option><option value="power_pool">Power Pool</option>
        <option value="balanced">Balanced</option><option value="submit_ready">Submit ready</option>
      </select></label>
      <label>Region<select value={region} onChange={e => setRegion(e.target.value)}>
        <option value="">All</option>{[...regions].filter(r => Boolean(r) && r !== "ALL").sort().map(r => <option key={r}>{r}</option>)}
      </select></label>
      <label>Delay<select value={delay} onChange={e => setDelay(e.target.value)}>
        <option value="">All</option><option value="0">D0</option><option value="1">D1</option>
      </select></label>
      <label>Readiness<select value={readiness} onChange={e => setReadiness(e.target.value)}>
        <option value="">All</option><option>READY</option><option>NEEDS_CORR</option><option>CONFLICT</option>
      </select></label>
      <label className="row"><input type="checkbox" checked={dedupe} onChange={e => setDedupe(e.target.checked)} />Dedupe clusters</label>
      <label className="row"><input type="checkbox" checked={conflicts} onChange={e => setConflicts(e.target.checked)} />Include conflicts</label>
    </div>
    <div className="rankings-actions" role="group" aria-label="Ranking actions">
      <button type="button" disabled={job.busy} onClick={sync}>Sync Unsubmitted</button>
      <button type="button" disabled={job.busy || !top10NeedsCorr.length} onClick={() => check(top10NeedsCorr)}>
        Check Corr &amp; PnL (Top 10)
      </button>
      <span role="status" aria-live="polite" data-busy={job.busy}>{job.message}</span>
      <SessionRequiredBanner error={job.error} />
    </div>
    <Card title="Passed Alpha Rankings" resource={resource}>
      {data && <>
        <small>{data.items.length} shown · {data.filtered_count} matching before deduplication</small>
        <RankedTable items={data.items} track={track} selected={selected}
          toggle={row => setSelected(row === selected ? undefined : row)} />
        {selected && data.items.includes(selected) && <RankingDrawer key={selected.id} row={selected}
          weights={data.presets[data.preset]} update={update} go={go} ask={ask} busy={job.busy} check={check}
          close={() => setSelected(undefined)} />}
      </>}
    </Card>
  </>;
}
