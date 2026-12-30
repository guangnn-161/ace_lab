import { useEffect, useRef, useState } from "react";
import { SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { draft, invertExpr, num, object, rows, scopeLabel, scopeQuery, str, studioFetch, studioPost, type Row } from "../../lib/studioApi";
import type { DraftExpr } from "../../lib/types";
import { Badge, Card, display, Feedback, metric, Sections, useStudio, useTask, type QuantProps, type SectionProps } from "./shared";

const tabs = { expression: "Expression Lab", templates: "Template Studio", operators: "Operator Atlas" };

function Diagnostics({ result }: { result: Row }) {
  const issues: unknown[] = Array.isArray(result.issues) ? result.issues : [];
  return <div className="diagnostics" role="status">
    <Badge value={result.ok === true ? "Valid" : result.ok === false ? "Invalid" : null} /> <code>{str(result.expr)}</code>
    {issues.map((item, i) => <p key={i}><b>{str(object(item).code) || str(item)}</b> {str(object(item).message)}</p>)}
  </div>;
}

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

function budgetSummary(budget: Row | undefined): string {
  if (!budget) return "";
  const ok = budget.pp_budget_ok === true ? "OK" : "OVER";
  const ops = num(budget.operators_pp) ?? 0;
  const flds = num(budget.n_fields) ?? 0;
  const single = budget.single_dataset === true ? "single dataset (est.)" : "multi/unknown dataset";
  const free = Array.isArray(budget.free_operators) ? budget.free_operators.length : 0;
  return `PP Budget: ${ok} · Net Ops ${ops}/8${free ? ` (${free} free)` : ""} · Fields ${flds}/3 · ${single}`;
}

export function AlphaLabView({ ctx, ask, update, go, section = "expression", choose }: QuantProps & SectionProps) {
  const [expression, setExpression] = useState("");
  const [hypothesis, setHypothesis] = useState("");
  const [template, setTemplate] = useState("rank({field})");
  const [templateName, setTemplateName] = useState("");
  const [search, setSearch] = useState("");
  const [validation, setValidation] = useState<Row>();
  const [budget, setBudget] = useState<Row>();
  const [budgetError, setBudgetError] = useState("");
  const [expanded, setExpanded] = useState<Row[]>();
  const [simJob, setSimJob] = useState<Row>();
  const [simResults, setSimResults] = useState<Row[]>();
  const [simError, setSimError] = useState<unknown>();
  const editor = useRef<HTMLTextAreaElement>(null);
  const pollTimer = useRef<number>();
  const task = useTask();
  // The local reference read seeds bundled signatures offline. With an empty registry
  // generate/validate would otherwise fail to recognize valid FastExpr operators.
  const registry = useStudio("operators/list?scope=REGULAR");
  const ready = rows(registry.data, "operators").length > 0;
  const operators = useStudio(ready && section === "operators" ? "generate/operators" : "");
  const saved = useStudio(section === "templates" ? "generate/templates/saved" : "");
  const ids = ctx.selected_fields;
  const scopeKey = JSON.stringify([scopeLabel(ctx), ids]);
  useEffect(() => {
    setExpanded(undefined);
    setValidation(undefined);
  }, [scopeKey]);

  const query = scopeQuery(ctx);
  query.set("field_ids", ids.join(","));
  const catalog = useStudio(ids.length ? "catalog/fields?" + query : "");
  const canValidate = ready && !catalog.loading && !task.busy;
  const metadata = rows(catalog.data, "fields");
  const fields = ids.map(id => metadata.find(f => f.id === id) ?? { id });
  const expr = expression.trim();

  // Live Power Pool / ATOM budget check (debounced 200ms, 0 BRAIN calls).
  useEffect(() => {
    if (!expr) {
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
  }, [expr, ctx.region, ctx.delay]);

  useEffect(() => () => {
    if (pollTimer.current) window.clearTimeout(pollTimer.current);
  }, []);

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

  function runQuickSimulate(expressions: string[]) {
    const cleaned = expressions.map(e => e.trim()).filter(Boolean);
    if (!cleaned.length) return;
    setSimError(undefined);
    setSimResults(undefined);
    void task.run(async () => {
      const res = object(await studioPost("simulate/quick", {
        expressions: cleaned,
        settings: {
          instrumentType: ctx.instrument,
          region: ctx.region,
          delay: ctx.delay,
          universe: ctx.universe,
          neutralization: ctx.neutralization,
          decay: ctx.decay,
          truncation: ctx.truncation,
        },
      }));
      const jobId = str(res.job_id);
      if (!jobId) throw new Error("No simulation job ID returned.");
      setSimJob({ id: jobId, status: "QUEUED", done: 0, total: cleaned.length, message: "Queued…" });
      pollJob(jobId);
    });
  }

  function cancelSimJob() {
    const jobId = str(simJob?.id);
    if (!jobId) return;
    void studioPost(`simulate/jobs/${encodeURIComponent(jobId)}/cancel`, {})
      .then(() => pollJob(jobId))
      .catch(err => setSimError(err));
  }

  function edit(text: string) {
    setExpression(text);
    setValidation(undefined);
  }
  function load(text: string, idea = "") {
    edit(text);
    setHypothesis(idea);
    choose("expression");
    requestAnimationFrame(() => editor.current?.focus());
  }
  function stage(item: DraftExpr) {
    return update(c => ({ draft_expressions: [...c.draft_expressions, item] }));
  }
  function changeDraft(item: DraftExpr, patch?: Partial<DraftExpr>) {
    return update(c => ({ draft_expressions: c.draft_expressions.flatMap(d =>
      d.id !== item.id || d.expression !== item.expression ? [d] : patch ? [{ ...d, ...patch }] : []) }));
  }
  function validate(item?: DraftExpr) {
    void task.run(async () => {
      const text = item?.expression ?? expr;
      // A draft from chat may reference unpinned fields. Only admit names confirmed by the local catalog.
      const names = [...new Set(text.match(/\b[A-Za-z_]\w*\b(?!\s*\()/g) ?? [])].filter(name => !ids.includes(name));
      const lookup = scopeQuery(ctx);
      lookup.set("field_ids", names.join(","));
      const extra = names.length ? rows(await studioFetch("catalog/fields?" + lookup), "fields").filter(r => names.includes(str(r.id))) : [];
      const result = rows(await studioPost("generate/validate", {
        expressions: [text], fields: [...fields, ...extra], multi_field: true,
      }), "results")[0];
      if (typeof result?.ok !== "boolean") throw new Error("No validation verdict returned.");
      setValidation(result);
      if (item) await changeDraft(item, { validation_status: result.ok ? "valid" : "invalid" });
    });
  }
  function validateAllDrafts() {
    if (!ctx.draft_expressions.length) return;
    void task.run(async () => {
      const exprs = ctx.draft_expressions.map(d => d.expression);
      const results = rows(await studioPost("generate/validate", {
        expressions: exprs, fields, multi_field: true,
      }), "results");
      await update(c => ({
        draft_expressions: c.draft_expressions.map((d, i) => {
          const r = results.find(item => str(item.expr) === d.expression) ?? results[i];
          return typeof r?.ok === "boolean"
            ? { ...d, validation_status: r.ok ? "valid" : "invalid" }
            : d;
        }),
      }));
    });
  }
  function dedupeDrafts() {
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
  function clearDrafts() {
    if (!ctx.draft_expressions.length) return;
    void update(() => ({ draft_expressions: [] }));
  }
  function insertOperator(name: string) {
    const node = editor.current;
    const start = node?.selectionStart ?? expression.length;
    const end = node?.selectionEnd ?? start;
    edit(expression.slice(0, start) + name + "(" + expression.slice(start, end) + ")" + expression.slice(end));
    choose("expression");
    requestAnimationFrame(() => {
      editor.current?.focus();
      editor.current?.setSelectionRange(start + name.length + 1, end + name.length + 1);
    });
  }
  function insertField(fieldId: string) {
    const node = editor.current;
    const start = node?.selectionStart ?? expression.length;
    const end = node?.selectionEnd ?? start;
    edit(expression.slice(0, start) + fieldId + expression.slice(end));
    choose("expression");
    requestAnimationFrame(() => {
      editor.current?.focus();
      const pos = start + fieldId.length;
      editor.current?.setSelectionRange(pos, pos);
    });
  }

  const current = draftStatus(validation, expr);
  function stageEditor(simulate: boolean) {
    void task.run(async () => {
      const item = { ...draft(expr, "user", hypothesis), validation_status: current };
      if (await stage(item) && simulate) go("master", "pool");
    });
  }

  const existingDrafts = new Set(ctx.draft_expressions.map(d => d.expression.trim()));
  const stageableValid = (expanded ?? []).filter(r => r.ok === true && str(r.expr).trim() && !existingDrafts.has(str(r.expr).trim()));
  function stageAllValid() {
    if (!stageableValid.length) return;
    void update(c => {
      const seen = new Set(c.draft_expressions.map(d => d.expression.trim()));
      const additions: DraftExpr[] = [];
      for (const r of stageableValid) {
        const text = str(r.expr).trim();
        if (!seen.has(text)) {
          seen.add(text);
          additions.push({ ...draft(text, "template"), validation_status: "valid" });
        }
      }
      return { draft_expressions: [...c.draft_expressions, ...additions] };
    });
  }

  function saveTemplate() {
    const name = templateName.trim();
    const text = template.trim();
    if (!name || !text) return;
    void task.run(async () => {
      await studioPost("generate/templates/saved", { name, template_text: text });
      setTemplateName("");
      saved.refresh();
    });
  }
  function deleteTemplate(id: unknown) {
    const tid = num(id);
    if (tid === undefined) return;
    void task.run(async () => {
      await studioFetch(`generate/templates/saved/${tid}`, { method: "DELETE" });
      saved.refresh();
    });
  }

  const freeOps = Array.isArray(budget?.free_operators) ? budget.free_operators.map(display) : [];
  const budgetIssues = Array.isArray(budget?.issues) ? budget.issues.map(display) : [];
  const simStatus = str(simJob?.status).toUpperCase();
  const simRunning = ["QUEUED", "RUNNING", "PENDING"].includes(simStatus);

  return <div className="stack quant">
    <header><small>{scopeLabel(ctx)}</small><h1>Alpha Lab</h1></header>
    <Sections tabs={tabs} section={section} choose={choose} />
    <SessionRequiredBanner error={task.error} />
    <SessionRequiredBanner error={simError} />
    <Feedback resource={registry} />
    {registry.data !== undefined && !ready && <p className="warn">No local operator signatures. Offline checks are unavailable.
      <button onClick={registry.refresh}>Retry</button></p>}
    <Feedback resource={catalog} />
    {task.busy && <p role="status">Working…</p>}
    <div className="quant-grid lab">
      <div className="stack">
        <section className="panel stack" hidden={section !== "expression"}>
          <label>FastExpr<textarea ref={editor} className="expression" rows={6} spellCheck={false} maxLength={4000}
            placeholder="Enter a FastExpr expression" value={expression} onChange={e => edit(e.target.value)} /></label>

          {expr && (budget || budgetError) && <div className="budget-meter row wrap" role="status" aria-label="Power Pool and ATOM Budget">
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

          <label>Hypothesis<input maxLength={1000} value={hypothesis} onChange={e => setHypothesis(e.target.value)} /></label>

          <div className="pinned-fields row wrap" aria-label="Pinned fields">
            <small>Insert pinned field:</small>
            {ids.length ? ids.map(fid =>
              <button key={fid} type="button" className="pinned-chip" title={`Insert ${fid} at cursor`}
                onClick={() => insertField(fid)}>+ {fid}</button>
            ) : <button type="button" className="quiet" onClick={() => go("data")}>Pin fields in Data &amp; Catalog →</button>}
          </div>

          <div className="row wrap">
            <button disabled={!expr || !canValidate} onClick={() => validate()}>Validate Offline</button>
            <button className="primary" disabled={!expr || task.busy || simRunning}
              onClick={() => runQuickSimulate([expr])}>Quick Simulate</button>
            <button disabled={!expr || task.busy} onClick={() => stageEditor(false)}>Stage Draft</button>
            <button disabled={!expr} onClick={() => edit(invertExpr(expr))}>Invert -(expr)</button>
            <button disabled={!expr} onClick={() => ask(
              `Explain this FastExpr expression and suggest targeted improvements for ${scopeLabel(ctx)}.\n` +
              `Pinned fields: ${ids.join(", ") || "none"}\n` +
              (budget ? `${budgetSummary(budget)}\n` : "") +
              (hypothesis ? `Hypothesis: ${hypothesis}\n` : "") +
              `Expression:\n${expr}`
            )}>Ask Agent Explain</button>
            <button disabled={!expr || task.busy} onClick={() => stageEditor(true)}>Send to Master Regular</button>
          </div>
        </section>

        {(simJob || simResults) && <section className="panel stack" aria-label="Quick Simulate Results">
          <div className="row wrap">
            <h2 className="grow" style={{ margin: 0 }}>Quick Simulate Results</h2>
            {simJob && <Badge value={simStatus} />}
            {simRunning && <button type="button" onClick={cancelSimJob}>Cancel</button>}
            <button type="button" className="quiet" onClick={() => go("portfolio", "rankings")}>Open Alpha Rankings →</button>
          </div>
          {simJob && <p role="status" style={{ margin: 0 }}>
            {str(simJob.message) || simStatus} ({num(simJob.done) ?? 0}/{num(simJob.total) ?? 0})
          </p>}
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
          </table></div> : <p>Simulation completed with no alpha records returned.</p>)}
        </section>}

        {section === "templates" && <>
          <section className="panel stack">
            <label>Template<textarea className="expression" value={template}
              onChange={e => { setTemplate(e.target.value); setExpanded(undefined); }} /></label>
            <div className="row wrap">
              <input aria-label="Template name" placeholder="Template name" maxLength={120}
                value={templateName} onChange={e => setTemplateName(e.target.value)} />
              <button type="button" disabled={!templateName.trim() || !template.trim() || task.busy}
                onClick={saveTemplate}>Save Template</button>
            </div>
            <p>{"{field} and {field2} bind to distinct pinned fields. "}{ids.join(", ") || "Pin fields in Data & Catalog first."}</p>
            <div className="row wrap">
              <button className="primary" disabled={!ids.length || !template.trim() || !canValidate}
                onClick={() => task.run(async () => {
                  const result = await studioPost("generate/templates/expand", {
                    templates: template.split("\n").filter(Boolean), field_ids: ids, field2_ids: ids, fields,
                    multi_field: true, max_combos: 100, sample: 100,
                  });
                  setExpanded(rows(result, "results"));
                })}>Expand &amp; Check</button>
              {expanded && <button type="button" disabled={!stageableValid.length} onClick={stageAllValid}>
                Stage All Valid (+{stageableValid.length})
              </button>}
            </div>
            {expanded && !expanded.length && <p>No bindings. Check the placeholders and pinned fields.</p>}
            {expanded?.map((r, i) => <div key={i}><Diagnostics result={r} />
              <button disabled={!str(r.expr)} onClick={() => stage({ ...draft(str(r.expr), "template"),
                validation_status: draftStatus(r, str(r.expr)) })}>Stage Draft</button></div>)}
          </section>
          <Card title="Saved templates" resource={saved}>
            {!rows(saved.data, "templates").length && <p>No saved templates.</p>}
            {rows(saved.data, "templates").map((r, i) => <div className="row" key={str(r.id) || i}>
              <button className="list-row grow"
                onClick={() => { setTemplate(str(r.template_text)); setTemplateName(str(r.name)); setExpanded(undefined); }}>
                <b>{display(r.name)}</b> <code>{str(r.template_text)}</code></button>
              <button type="button" aria-label={`Delete template ${display(r.name)}`}
                onClick={() => deleteTemplate(r.id)}>×</button>
            </div>)}
          </Card>
        </>}
        {section === "operators" && <Card title="Operator Atlas" resource={operators}>
          <input type="search" aria-label="Search operators" placeholder="Search operators" value={search} onChange={e => setSearch(e.target.value)} />
          <div className="scroll ledger">
            {rows(operators.data, "operators").filter(r => str(r.name).includes(search.trim().toLowerCase())).map(r =>
              <button className="list-row" key={str(r.name)} onClick={() => insertOperator(str(r.name))}>
                <b>{str(r.name)}</b><code>{display(r.params)}</code></button>)}
            {!rows(operators.data, "operators").some(r => str(r.name).includes(search.trim().toLowerCase())) && <p>No matching operators.</p>}
          </div>
        </Card>}
        {validation && <Diagnostics result={validation} />}
      </div>
      <section className="panel stack drafts">
        <div className="row wrap">
          <h2 className="grow" style={{ margin: 0 }}>Staged Drafts <span className="count">{ctx.draft_expressions.length}</span></h2>
        </div>
        <div className="drafts-toolbar row wrap">
          <button type="button" disabled={!ctx.draft_expressions.length || !canValidate} onClick={validateAllDrafts}>Validate All</button>
          <button type="button" disabled={!ctx.draft_expressions.length || task.busy || simRunning}
            onClick={() => runQuickSimulate(ctx.draft_expressions.map(d => d.expression))}>Simulate Drafts</button>
          <button type="button" disabled={ctx.draft_expressions.length < 2} onClick={dedupeDrafts}>Dedupe</button>
          <button type="button" disabled={!ctx.draft_expressions.length} onClick={clearDrafts}>Clear All</button>
        </div>
        {!ctx.draft_expressions.length && <p>Stage an expression here or send one from Assistant Chat.</p>}
        {ctx.draft_expressions.slice().reverse().map(d => <article key={d.id} className="stack">
          <div><span className="badge">{d.source}</span> <Badge value={d.validation_status ?? "unvalidated"} /></div>
          <code>{d.expression}</code>
          <div className="row wrap">
            <button onClick={() => load(d.expression, d.hypothesis ?? "")}>Load</button>
            <button disabled={!canValidate} onClick={() => validate(d)}>Validate</button>
            <button onClick={() => changeDraft(d, { expression: invertExpr(d.expression), validation_status: "unvalidated" })}>Invert</button>
            <button disabled={task.busy || simRunning} onClick={() => runQuickSimulate([d.expression])}>Simulate</button>
            <button onClick={() => changeDraft(d)}>Remove</button>
          </div>
        </article>)}
      </section>
    </div>
  </div>;
}

function draftStatus(result: Row | undefined, expr: string): DraftExpr["validation_status"] {
  return result?.expr === expr && typeof result.ok === "boolean" ? result.ok ? "valid" : "invalid" : "unvalidated";
}
