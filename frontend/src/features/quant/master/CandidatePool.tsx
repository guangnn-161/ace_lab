import { useState } from "react";
import { masterApi, type MasterSourceSelector } from "../../../lib/masterRegularApi";
import { num, object, rows, str, studioFetch, type Row } from "../../../lib/studioApi";
import type { StudioContext } from "../../../lib/types";
import { Badge, display, Table, useTask } from "../shared";

export function CandidatePool({
  runId,
  revision,
  scopeIds,
  candidates,
  terms,
  selectedCandidates,
  selectedTerms,
  setSelectedCandidates,
  setSelectedTerms,
  ctx,
  projectId,
  refresh,
  onUseAs,
}: {
  runId: string;
  revision: number;
  scopeIds: string[];
  candidates: Row[];
  terms: Row[];
  selectedCandidates: string[];
  selectedTerms: string[];
  setSelectedCandidates: (ids: string[]) => void;
  setSelectedTerms: (ids: string[]) => void;
  ctx: StudioContext;
  projectId?: string;
  refresh: () => void;
  onUseAs: (candidateId: string, termId?: string) => void;
}) {
  const task = useTask();
  const [filter, setFilter] = useState("ALL");
  const [notice, setNotice] = useState("");
  const [importReport, setImportReport] = useState<Row>();
  const [rawIds, setRawIds] = useState("");

  const visible = candidates.filter(c => filter === "ALL" || str(c.state).toUpperCase() === filter);
  const toggle = (list: string[], id: string, setter: (ids: string[]) => void) =>
    setter(list.includes(id) ? list.filter(x => x !== id) : [...list, id]);

  function importRecent(dryRun: boolean) {
    void task.run(async () => {
      setNotice("");
      const manual = rawIds
        .split(/[\s,]+/)
        .map(s => s.trim())
        .filter(Boolean)
        .slice(0, 100);
      let sources: MasterSourceSelector[];
      if (manual.length) {
        sources = manual.map(ref => ({ kind: "sim_results", ref }));
      } else {
        const res = await studioFetch("analytics/results?limit=100");
        const found = rows(res, "results")
          .map(r => str(r.id) || (num(r.id) !== undefined ? String(r.id) : ""))
          .filter(Boolean)
          .slice(0, 100);
        if (!found.length) throw new Error("No historical sim_results returned for import.");
        sources = found.map(ref => ({ kind: "sim_results", ref }));
      }
      const report = await masterApi.importHistory(runId, revision, sources, dryRun, projectId);
      setImportReport(report);
      setNotice(
        `${dryRun ? "Dry-run preview" : "Imported"}: ${display(report.accepted)} accepted · ${display(report.duplicates)} duplicates · ${display(report.rejected)} rejected (0 BRAIN calls).`,
      );
      if (!dryRun) refresh();
    });
  }

  function stageDrafts() {
    void task.run(async () => {
      setNotice("");
      const exprs = ctx.draft_expressions.map(d => d.expression.trim()).filter(Boolean).slice(0, 50);
      if (!exprs.length) throw new Error("No Alpha Lab drafts to stage.");
      if (!scopeIds.length) throw new Error("This run has no scopes.");
      await masterApi.stageCandidates(runId, revision, exprs, scopeIds.slice(0, 1), projectId);
      setNotice(`Staged ${exprs.length} Alpha Lab draft(s) locally (0 BRAIN calls).`);
      refresh();
    });
  }

  const states = ["ALL", ...new Set(candidates.map(c => str(c.state).toUpperCase()).filter(Boolean))];
  return <div className="stack">
    <section className="panel stack">
      <h2>Historical &amp; Draft Import (0 BRAIN calls)</h2>
      <div className="row wrap">
        <button disabled={task.busy} onClick={() => importRecent(true)}>Preview Import (100)</button>
        <button className="primary" disabled={task.busy} onClick={() => importRecent(false)}>Import Recent Sim Results</button>
        <button disabled={task.busy || !ctx.draft_expressions.length} onClick={stageDrafts}>
          Stage Alpha Lab Drafts ({ctx.draft_expressions.length})
        </button>
      </div>
      <input
        type="text"
        aria-label="Specific sim_results IDs"
        placeholder="Optional: comma-separated sim_results IDs (blank = latest 100)"
        value={rawIds}
        onChange={e => setRawIds(e.target.value)}
      />
      {task.error !== undefined && <p className="warn" role="alert">{String(task.error instanceof Error ? task.error.message : task.error)}</p>}
      {notice && <output>{notice}</output>}
      {importReport && <div className="row wrap">
        <Badge value="PASS" />
        <span>Accepted: {display(importReport.accepted)}</span>
        <span>Duplicates: {display(importReport.duplicates)}</span>
        <span>Rejected: {display(importReport.rejected)}</span>
      </div>}
    </section>

    <section className="panel stack">
      <div className="row wrap">
        <h2 className="grow">Candidate Pool ({visible.length}/{candidates.length})</h2>
        <div className="row wrap">
          {states.map(s => <button key={s} aria-pressed={filter === s} onClick={() => setFilter(s)}>{s}</button>)}
        </div>
      </div>
      <Table
        data={visible}
        columns={{
          expression: "Expression",
          state: "State",
          core_hash: "Core",
          reasons: "Reasons",
        }}
        empty="No candidates in this run yet. Import historical sim_results or stage Alpha Lab drafts."
        actions={r => {
          const cid = str(r.candidate_id) || str(r.id);
          const matchingTerm = terms.find(t => str(t.candidate_id) === cid && str(t.state) === "VERIFIED");
          return <div className="row wrap">
            <label className="row">
              <input
                type="checkbox"
                checked={selectedCandidates.includes(cid)}
                onChange={() => toggle(selectedCandidates, cid, setSelectedCandidates)}
                aria-label={"Select candidate " + cid}
              />
              <span>Quote</span>
            </label>
            <button onClick={() => onUseAs(cid, matchingTerm ? str(matchingTerm.term_id) || str(matchingTerm.id) : undefined)}>
              Use as…
            </button>
          </div>;
        }}
      />
    </section>

    <section className="panel stack">
      <h2>Reusable Terms ({terms.length})</h2>
      <Table
        data={terms}
        columns={{
          expression: "Expression",
          state: "State",
          ordinal: "Ord",
          reasons: "Exclusion reasons",
        }}
        empty="No training terms extracted yet. Import verified Train observations to build terms."
        actions={r => {
          const tid = str(r.term_id) || str(r.id);
          const usable = str(r.state) === "VERIFIED";
          const prov = object(r.provenance);
          return <div className="row wrap">
            <span className="badge">{str(prov.kind) || "TERM"}</span>
            <label className="row">
              <input
                type="checkbox"
                disabled={!usable}
                checked={selectedTerms.includes(tid)}
                onChange={() => toggle(selectedTerms, tid, setSelectedTerms)}
                aria-label={"Select term " + tid}
              />
              <span>Seed</span>
            </label>
          </div>;
        }}
      />
    </section>
  </div>;
}
