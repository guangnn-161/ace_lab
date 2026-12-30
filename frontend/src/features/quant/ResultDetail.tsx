import { useState } from "react";
import { SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { draft, invertExpr, num, object, rows, str, studioPost, type Row } from "../../lib/studioApi";
import { Card, display, metric, Table, useStudio, useTask, type QuantProps } from "./shared";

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

export function ResultDetail({ row, close, ask, update, go }: QuantProps & { row: Row; close: () => void }) {
  const id = str(row.alpha_id);
  const region = str(row.region);
  const expr = str(row.expr);
  const pnl = useStudio(id ? "analytics/alpha/" + encodeURIComponent(id) + "/pnl" : "");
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
    <p>{display(region)} · Sharpe {metric(row.sharpe)} · Fitness {metric(row.fitness)} · Checks{" "}
      {row.passed === true ? "Pass" : row.passed === false ? "Fail" : "—"}</p>
    {Array.isArray(row.reasons) && row.reasons.length > 0 && <p>{display(row.reasons)}</p>}
    {id ? <Card title="PnL" resource={pnl}><Pnl data={pnl.data} /></Card> : <p>This result has no alpha ID.</p>}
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
