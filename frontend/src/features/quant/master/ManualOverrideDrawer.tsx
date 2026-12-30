import { useEffect, useRef, useState } from "react";
import { SessionRequiredBanner } from "../../../components/SessionRequiredBanner";
import { masterApi } from "../../../lib/masterRegularApi";
import { draft, invertExpr, num, object, rows, scopeLabel, scopeQuery, str, studioFetch, studioPost, type Row } from "../../../lib/studioApi";
import type { StudioContext } from "../../../lib/types";
import type { UpdateContext } from "../../../lib/useStudioContext";
import { Badge, Card, display, Feedback, metric, Sections, useStudio, useTask } from "../shared";

type Props = {
  open: boolean;
  onClose: () => void;
  ctx: StudioContext;
  update: UpdateContext;
  ask: (prompt: string) => void;
  activeRunId?: string;
  revision: number;
  scopeIds: string[];
  projectId?: string;
  onStaged?: () => void;
};

const TABS = { inspector: "FastExpr Inspector", operators: "Operator Atlas" };

function fmtNum(val: unknown, digits = 2) {
  const n = num(val);
  return n === undefined ? "—" : n.toFixed(digits);
}

function parseJobResults(job: Row): Row[] {
  const raw = job.result_json;
  if (typeof raw === "string" && raw.trim()) {
    try { return rows(JSON.parse(raw) as unknown, "results"); }
    catch { return []; }
  }
  return rows(job.result, "results");
}

export function ManualOverrideDrawer({
  open, onClose, ctx, update, ask, activeRunId, revision, scopeIds, projectId, onStaged,
}: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const pollTimer = useRef<number>();
  const [section, setSection] = useState("inspector");
  const [expression, setExpression] = useState("");
  const [search, setSearch] = useState("");
  const [budget, setBudget] = useState<Row>();
  const [budgetError, setBudgetError] = useState("");
  const [validation, setValidation] = useState<Row>();
  const [simJob, setSimJob] = useState<Row>();
  const [simResults, setSimResults] = useState<Row[]>();
  const [simError, setSimError] = useState<unknown>();
  const [stageNotice, setStageNotice] = useState("");
  const task = useTask();

  const registry = useStudio(open ? "operators/list?scope=REGULAR" : "");
  const ready = rows(registry.data, "operators").length > 0;
  const operators = useStudio(open && ready && section === "operators" ? "generate/operators" : "");
  const ids = ctx.selected_fields;
  const query = scopeQuery(ctx);
  query.set("field_ids", ids.join(","));
  const catalog = useStudio(open && ids.length ? "catalog/fields?" + query : "");
  const metadata = rows(catalog.data, "fields");
  const fields = ids.map(id => metadata.find(f => f.id === id) ?? { id });
  const expr = expression.trim();

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open]);

  useEffect(() => {
    if (!open || !expr) {
      setBudget(undefined);
      setBudgetError("");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void studioFetch<Row>("generate/budget", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expression: expr, region: ctx.region, delay: ctx.delay }),
        signal: controller.signal,
      }).then(res => {
        if (!controller.signal.aborted) {
          setBudget(res);
          setBudgetError("");
        }
      }).catch(err => {
        if (!controller.signal.aborted) {
          setBudget(undefined);
          setBudgetError(err instanceof Error ? err.message : "Budget check unavailable");
        }
      });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [open, expr, ctx.region, ctx.delay]);

  useEffect(() => () => {
    if (pollTimer.current) window.clearTimeout(pollTimer.current);
  }, []);

  if (!open) return null;

  function pollJob(jobId: string) {
    if (pollTimer.current) window.clearTimeout(pollTimer.current);
    const tick = async () => {
      try {
        const job = object(await studioFetch("simulate/jobs/" + encodeURIComponent(jobId)));
        setSimJob(job);
        const status = str(job.status).toUpperCase();
        if (["QUEUED", "RUNNING", "PENDING"].includes(status)) {
          pollTimer.current = window.setTimeout(() => { void tick(); }, 1500);
        } else if (status === "COMPLETED") {
          setSimResults(parseJobResults(job));
        } else if (status === "FAILED") {
          setSimError(new Error(str(job.error) || "Simulation job failed."));
        }
      } catch (err) {
        setSimError(err);
      }
    };
    void tick();
  }

  function quickSimulate() {
    if (!expr) return;
    setSimError(undefined);
    setSimResults(undefined);
    void task.run(async () => {
      const res = object(await studioPost("simulate/quick", {
        expressions: [expr],
        settings: {
          instrumentType: ctx.instrument, region: ctx.region, delay: ctx.delay,
          universe: ctx.universe, neutralization: ctx.neutralization,
          decay: ctx.decay, truncation: ctx.truncation,
        },
      }));
      const jobId = str(res.job_id);
      if (!jobId) throw new Error("No simulation job ID returned.");
      setSimJob({ id: jobId, status: "QUEUED", done: 0, total: 1, message: "Queued…" });
      pollJob(jobId);
    });
  }

  function cancelSim() {
    const jobId = str(simJob?.id);
    if (!jobId) return;
    void studioPost(`simulate/jobs/${encodeURIComponent(jobId)}/cancel`, {})
      .then(() => pollJob(jobId))
      .catch(err => setSimError(err));
  }

  function validate() {
    if (!expr) return;
    setStageNotice("");
    void task.run(async () => {
      const result = rows(await studioPost("generate/validate", {
        expressions: [expr], fields, multi_field: true,
      }), "results")[0];
      if (typeof result?.ok !== "boolean") throw new Error("No validation verdict returned.");
      setValidation(result);
    });
  }

  function stageIntoRun() {
    if (!expr) return;
    setStageNotice("");
    void task.run(async () => {
      if (activeRunId) {
        await masterApi.stageCandidates(activeRunId, revision, [expr], scopeIds, projectId);
        setStageNotice(`Staged into Master Regular run ${activeRunId.slice(0, 8)}.`);
        onStaged?.();
      } else {
        await update(c => ({ draft_expressions: [...c.draft_expressions, draft(expr, "user")] }));
        setStageNotice("No active run — queued into AI Candidate Queue.");
      }
    });
  }

  function insertText(snippet: string, wrap = false) {
    const node = editor.current;
    const start = node?.selectionStart ?? expression.length;
    const end = node?.selectionEnd ?? start;
    const next = wrap
      ? expression.slice(0, start) + snippet + "(" + expression.slice(start, end) + ")" + expression.slice(end)
      : expression.slice(0, start) + snippet + expression.slice(end);
    setExpression(next);
    setValidation(undefined);
    setSection("inspector");
    requestAnimationFrame(() => {
      editor.current?.focus();
      const pos = wrap ? start + snippet.length + 1 : start + snippet.length;
      editor.current?.setSelectionRange(pos, wrap ? end + snippet.length + 1 : pos);
    });
  }

  const freeOps = Array.isArray(budget?.free_operators) ? budget.free_operators.map(display) : [];
  const budgetIssues = Array.isArray(budget?.issues) ? budget.issues.map(display) : [];
  const simStatus = str(simJob?.status).toUpperCase();
  const simRunning = ["QUEUED", "RUNNING", "PENDING"].includes(simStatus);

  return <dialog ref={dialogRef} className="override-dialog" aria-label="Manual Override Inspector"
    onClose={onClose} onClick={e => { if (e.target === dialogRef.current) onClose(); }}>
    <div className="stack quant" style={{ gap: 12 }}>
      <header className="row wrap">
        <div className="grow">
          <small>{scopeLabel(ctx)} · Escape Hatch</small>
          <h2 style={{ margin: "2px 0 0" }}>Manual Override · FastExpr Inspector</h2>
        </div>
        <button type="button" onClick={onClose}>Close</button>
      </header>

      <Sections tabs={TABS} section={section} choose={setSection} />
      <SessionRequiredBanner error={task.error} />
      <SessionRequiredBanner error={simError} />
      {stageNotice && <p className="pass" role="status" style={{ margin: 0 }}>{stageNotice}</p>}

      {section === "inspector" ? <div className="stack">
        <label>FastExpr
          <textarea ref={editor} className="expression" rows={5} spellCheck={false} maxLength={4000}
            placeholder="Paste or inspect a FastExpr expression (e.g. rank(ts_backfill(close, 5)))"
            value={expression} onChange={e => { setExpression(e.target.value); setValidation(undefined); setStageNotice(""); }} />
        </label>

        {expr && (budget || budgetError) && <div className="budget-meter row wrap" role="status">
          {budget ? <>
            <span className={"badge " + (budget.pp_budget_ok === true ? "pass" : "fail")}>
              PP Budget: {budget.pp_budget_ok === true ? "OK" : "Over"}
            </span>
            <span className="budget-pill">Net Ops <b>{num(budget.operators_pp) ?? 0}/8</b>
              {freeOps.length > 0 && <small> ({freeOps.length} free)</small>}</span>
            <span className="budget-pill">Fields <b>{num(budget.n_fields) ?? 0}/3</b></span>
            <span className={"badge " + (budget.single_dataset === true ? "pass" : "warn")}>
              {budget.single_dataset === true ? "Single Dataset (est.)" : "Multi / Unknown Dataset"}
            </span>
            {budgetIssues.map((msg, i) => <span key={i} className="budget-issue">{msg}</span>)}
          </> : <small className="warn">{budgetError}</small>}
        </div>}

        {ids.length > 0 && <div className="pinned-fields row wrap">
          <small>Insert pinned field:</small>
          {ids.map(fid => <button key={fid} type="button" className="pinned-chip"
            onClick={() => insertText(fid)}>+ {fid}</button>)}
        </div>}

        <div className="row wrap">
          <button type="button" disabled={!expr || !ready || task.busy} onClick={validate}>Validate Offline</button>
          <button type="button" className="primary" disabled={!expr || task.busy || simRunning} onClick={quickSimulate}>Quick Simulate</button>
          <button type="button" disabled={!expr || task.busy} onClick={stageIntoRun}>
            {activeRunId ? `Stage into Run ${activeRunId.slice(0, 8)}` : "Queue Candidate"}
          </button>
          <button type="button" disabled={!expr} onClick={() => setExpression(invertExpr(expr))}>Invert -(expr)</button>
          <button type="button" disabled={!expr} onClick={() => {
            ask(`Inspect and optimize this FastExpr for ${scopeLabel(ctx)}:\n${expr}`);
            onClose();
          }}>Ask Agent Explain</button>
        </div>

        {validation && <div className="diagnostics" role="status">
          <Badge value={validation.ok === true ? "Valid" : "Invalid"} /> <code>{str(validation.expr)}</code>
          {(Array.isArray(validation.issues) ? validation.issues : []).map((item, i) =>
            <p key={i}><b>{str(object(item).code) || str(item)}</b> {str(object(item).message)}</p>)}
        </div>}

        {(simJob || simResults) && <section className="panel stack">
          <div className="row wrap">
            <strong className="grow">Quick Simulate</strong>
            {simJob && <Badge value={simStatus} />}
            {simRunning && <button type="button" onClick={cancelSim}>Cancel</button>}
          </div>
          {simJob && <small>{str(simJob.message) || simStatus} ({num(simJob.done) ?? 0}/{num(simJob.total) ?? 0})</small>}
          {simResults && (simResults.length ? <div className="scroll ledger"><table>
            <thead><tr><th>Alpha ID</th><th className="numeric">Sharpe</th><th className="numeric">Fitness</th>
              <th className="numeric">Turnover</th><th className="numeric">Margin bps</th><th>Checks</th></tr></thead>
            <tbody>{simResults.map((r, i) => <tr key={str(r.alpha_id) || i}>
              <td><code>{display(r.alpha_id)}</code></td>
              <td className="numeric">{fmtNum(r.sharpe)}</td>
              <td className="numeric">{fmtNum(r.fitness)}</td>
              <td className="numeric">{metric(r.turnover, true)}</td>
              <td className="numeric">{fmtNum(r.margin_bps, 2)}</td>
              <td><Badge value={r.passed === true ? "Pass" : r.passed === false ? "Fail" : null} /></td>
            </tr>)}</tbody>
          </table></div> : <p>No alpha records returned.</p>)}
        </section>}
      </div> : <Card title="Operator Atlas" resource={operators}>
        <Feedback resource={registry} />
        <input type="search" aria-label="Search operators" placeholder="Search operators"
          value={search} onChange={e => setSearch(e.target.value)} />
        <div className="scroll ledger">
          {rows(operators.data, "operators").filter(r => str(r.name).includes(search.trim().toLowerCase())).map(r =>
            <button key={str(r.name)} type="button" className="list-row" onClick={() => insertText(str(r.name), true)}>
              <b>{str(r.name)}</b><code>{display(r.params)}</code>
            </button>)}
        </div>
      </Card>}
    </div>
  </dialog>;
}
