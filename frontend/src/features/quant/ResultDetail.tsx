import { useEffect, useRef, useState } from "react";
import { SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { alphaDossierPath, draft, invertExpr, num, object, rows, str, studioPost, type Row } from "../../lib/studioApi";
import { Card, display, Feedback, metric, Properties, Table, useStudio, useTask, type QuantProps } from "./shared";

function Pnl({ data }: { data: unknown }) {
  const points = rows(object(data).pnl ?? data, "points").flatMap(p => {
    const value = num(p.pnl);
    return value === undefined ? [] : [{ value, date: str(p.date) }];
  });
  if (!points.length) return <p>No cumulative PnL series available.</p>;
  const min = points.reduce((v, p) => Math.min(p.value, v), Infinity);
  const max = points.reduce((v, p) => Math.max(p.value, v), -Infinity);
  const last = points[points.length - 1];
  const line = points.map(({ value }, i) => [5 + i / Math.max(points.length - 1, 1) * 590,
    min === max ? 75 : 142 - (value - min) / (max - min) * 134]);
  const summary = "Min " + metric(min) + " · Max " + metric(max) + " · Last " + metric(last.value);
  return <figure className="pnl">
    <figcaption>Cumulative PnL · {display(points[0].date)} – {display(last.date)} · {display(object(data).source)}</figcaption>
    <svg viewBox="0 0 600 150" role="img" aria-label={summary}>
      <path d="M0 8h600 M0 75h600 M0 142h600" stroke="var(--border)" />
      <polyline fill="none" stroke="var(--green-bright)" strokeWidth="2" strokeLinejoin="round" points={line.join(" ")} />
      <circle cx={line.at(-1)?.[0]} cy={line.at(-1)?.[1]} r="3" fill="var(--green-bright)" />
    </svg>
    <code>{summary}</code>
  </figure>;
}

export function EvidenceBadge({ value, count }: { value: string; count?: number }) {
  const label = value.toUpperCase();
  const color = label === "PASS" ? "grade-S" : ["FAIL", "ERROR"].includes(label) ? "grade-C"
    : label === "OFFICIAL" ? "grade-A" : label === "CACHED" ? "" : "grade-B";
  return <span className={"readiness-badge " + color}>{label}{count != null && " " + count}</span>;
}

function localTime(seconds: unknown) {
  return typeof seconds === "number" && seconds > 0 ? new Date(seconds * 1000).toLocaleString() : "—";
}

export function AlphaDetail({ id, legacy, close }: { id: string; legacy: boolean; close: () => void }) {
  const resource = useStudio(alphaDossierPath(id, legacy));
  const d = object(resource.data);
  const drawer = useRef<HTMLElement>(null);
  useEffect(() => {
    drawer.current?.focus({ preventScroll: true });
    drawer.current?.scrollIntoView({ block: "start" });
  }, []);
  const themes = ["themes", "pyramids", "competitions"].flatMap(kind =>
    rows(d[kind]).map(row => ({ ...row, kind: kind.slice(0, -1), name: row.name || row.id })));
  const tests = rows(d.submission_tests);
  return <section className="stack rankings-drawer" tabIndex={-1} ref={drawer} aria-label={"Alpha Detail " + id}
    onKeyDown={e => { if (e.key === "Escape") close(); }}>
    <div className="row wrap"><h2 className="grow">Alpha Detail · {id}</h2>
      {resource.data !== undefined && <><span>{display(d.status)} · {display(d.alpha_type)}</span>
        <EvidenceBadge value={str(d.freshness)} /></>}
      <button onClick={close}>Close</button>
    </div>
    <Feedback resource={resource} />
    {resource.data !== undefined && <>
      <Properties data={{ source: d.source, created_at: localTime(d.created_at), synced_at: localTime(d.synced_at),
        evidence_at: localTime(d.evidence_at), updated_at: localTime(d.updated_at) }} />
      {(d.alpha_type === "SUPER" && (d.selection || d.combo) ? ["selection", "combo"] : ["formula"]).map(k =>
        <div key={k} className="stack"><b>{k[0].toUpperCase() + k.slice(1)}</b>
          <code style={{ whiteSpace: "pre-wrap" }}>{display(d[k])}</code></div>)}
      <Properties data={{ region: d.region, universe: d.universe, delay: d.delay, neutralization: d.neutralization,
        decay: d.decay, truncation: d.truncation, test_period: d.test_period, fields: d.fields, datasets: d.datasets }} />
      <h3>Metrics &amp; correlations</h3>
      <Properties data={{ sharpe: metric(d.sharpe), fitness: metric(d.fitness), turnover: metric(d.turnover, true),
        returns: metric(d.returns, true), margin: metric(d.margin), drawdown: metric(d.drawdown, true),
        sub_universe_sharpe: metric(d.sub_universe_sharpe), two_year_sharpe: metric(d.two_year_sharpe),
        self_corr: metric(d.self_corr), prod_corr: metric(d.prod_corr), powerpool_corr: metric(d.powerpool_corr) }} />
      <h3>Submission checks · {d.all_checks_pass ? "Official checks passed" : "Not cleared"}</h3>
      {tests.length ? <div className="scroll ledger"><table>
        <thead><tr><th>Check</th><th>Result</th><th>Value</th><th>Limit</th><th>Message</th></tr></thead>
        <tbody>{tests.map((t, i) => <tr key={i}><td>{display(t.name)}</td>
          <td><EvidenceBadge value={display(t.result)} /></td><td>{display(t.value)}</td>
          <td>{display(t.limit)}</td><td>{display(t.message)}</td></tr>)}</tbody>
      </table></div> : <p>No checks stored.</p>}
      <h3>Themes · multiplier {metric(d.theme_multiplier)}</h3>
      <Table data={themes} columns={{ kind: "Kind", name: "Name", multiplier: "Multiplier" }} />
      <h3>Lineage</h3>
      <Table data={rows(d.lineage)} columns={{ source: "Source", job_id: "Job", run_id: "Run", round_no: "Round",
        candidate_id: "Candidate", parent_alpha_id: "Parent", trial_id: "Trial" }} />
      <h3>Cached PnL</h3>
      <Pnl data={{ source: "Local", points: d.pnl_points }} />
    </>}
  </section>;
}

export function ResultDetail({ row, close, ask, update, go }: QuantProps & { row: Row; close: () => void }) {
  const id = str(row.alpha_id);
  const region = str(row.region);
  const expr = str(row.expr);
  const pnl = useStudio(id ? alphaDossierPath(id) : "");
  const task = useTask();
  const [kind, setKind] = useState("near-miss");
  const [scan, setScan] = useState<Row>();
  const [combo, setCombo] = useState<Row>();
  const results = object(scan?.results);
  const match = rows(results, "rows").find(r => r.alpha_id === id);
  async function stage(expression: string) {
    if (await update(c => ({ draft_expressions: [...c.draft_expressions, draft(expression, "rescue")] })))
      go("alpha", "expression");
  }
  function rescue() {
    void task.run(async () => {
      setScan(undefined);
      setCombo(undefined);
      const command = () => ({ request_id: crypto.randomUUID(), expected_revision: 0, region });
      setScan(object(await studioPost("rescue-tuner/clinic/" + kind + "/scan", command())));
      setCombo(object(await studioPost("rescue-tuner/combo/plans", {
        ...command(), kind: "COMPLEMENTARY", parent_ref: { kind: "ALPHA", id },
      })));
    });
  }
  return <section className="panel stack drawer">
    <div className="row"><h2 className="grow">Detail &amp; PnL · {display(id)}</h2><button onClick={close}>Close</button></div>
    <code>{display(expr)}</code>
    <p>{display(region)} · Sharpe {metric(row.sharpe)} · Fitness {metric(row.fitness)} · Simulation gate{" "}
      {row.passed === true ? "Qualified" : row.passed === false ? "Not qualified" : "—"}</p>
    {Array.isArray(row.reasons) && row.reasons.length > 0 && <p>{display(row.reasons)}</p>}
    {id ? <Card title="Cached PnL" resource={pnl}><Pnl data={{ source: "Local", points: object(pnl.data).pnl_points }} /></Card> : <p>This result has no alpha ID.</p>}
    <div className="row wrap">
      <button disabled={!expr} onClick={() => stage(invertExpr(expr))}>Invert -(expr) → Alpha Lab</button>
      <button disabled={!expr} onClick={async () => {
        if (await update(c => ({ draft_expressions: [...c.draft_expressions, draft(expr, "rescue")] })))
          go("master", "pool");
      }}>Use in Master Pool</button>
      <button onClick={() => ask("Analyze alpha " + id + " in " + region + " and suggest a rescue hypothesis.\n" +
        expr + "\nSharpe " + metric(row.sharpe) + " · Fitness " + metric(row.fitness) + " · Checks " + display(row.reasons))}>
        Ask Agent to Analyze</button>
    </div>
    <div className="row wrap">
      <select aria-label="Clinic kind" disabled={task.busy} value={kind} onChange={e => { setKind(e.target.value); setScan(undefined); setCombo(undefined); }}>
        <option value="near-miss">Near miss</option><option value="negation">Negation</option><option value="field-gap">Field gap</option>
      </select>
      <button disabled={!id || !region || task.busy} onClick={rescue}>{task.busy ? "Scanning…" : "Rescue Clinic Scan"}</button>
    </div>
    <SessionRequiredBanner error={task.error} />
    {scan && (kind === "near-miss" ? <Table data={rows(match, "suggestions")}
      columns={{ parameter: "Parameter", current: "Current", reason: "Reason" }} empty="No near-miss suggestions for this alpha." />
      : <Table data={rows(results, "proposals")} columns={{ expression: "Regional proposal", status: "Status", reasons: "Reasons" }}
        actions={r => <button disabled={!str(r.expression)} onClick={() => stage(str(r.expression))}>Stage</button>} />)}
    {combo && <Table data={rows(combo, "candidates")} columns={{ expression: "Combination", status: "Status", fitness_delta: "Δ Fitness" }}
      actions={r => <button disabled={!str(r.expression) || r.status !== "SELECTED"} onClick={() => stage(str(r.expression))}>Stage</button>} />}
  </section>;
}
