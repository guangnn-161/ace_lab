import { useState } from "react";
import { superApi, type SuperSelectionQuote } from "../../../lib/masterSuperApi";
import { num, object, str, type Row } from "../../../lib/studioApi";
import { Badge, display, useTask } from "../shared";

type Props = {
  runId: string;
  revision: number;
  detail?: Row;
  selectedPairs: string[];
  components: Row[];
  projectId?: string;
  onRefresh: () => void;
  ask: (prompt: string) => void;
};

export function SuperQuotePanel({
  runId,
  revision,
  detail,
  selectedPairs,
  components,
  projectId,
  onRefresh,
  ask,
}: Props) {
  const task = useTask();
  const [purpose, setPurpose] = useState<"ROUND" | "SELECTION_PREVIEW" | "SOURCE_SENSITIVITY">("ROUND");
  const [cap, setCap] = useState(6);
  const [studyKey, setStudyKey] = useState("cohort-v1");
  const [quote, setQuote] = useState<Row | null>(() => {
    const q = object(detail?.latest_quote);
    return str(q.quote_id) ? q : null;
  });
  const [notice, setNotice] = useState("");
  const scopes = Object.keys(object(detail?.scopes));
  const selComponents = components.filter(c => str(c.kind) === "SELECTION").map(c => str(c.id));
  const activeQuote = quote ?? (str(object(detail?.latest_quote).quote_id) ? object(detail?.latest_quote) : null);
  const quoteId = str(activeQuote?.quote_id);
  const seal = str(activeQuote?.seal);
  const state = str(detail?.state);
  const receipts = Array.isArray(detail?.receipts) ? detail.receipts as Row[] : [];
  const reconcileReceipt = receipts.find(r => str(r.state) === "UNKNOWN" || str(r.state) === "RECONCILE_REQUIRED");

  function buildSelection(): SuperSelectionQuote {
    if (purpose === "SELECTION_PREVIEW") {
      return { purpose, scope_ids: scopes.slice(0, 1), selection_ids: selComponents.slice(0, 20), proposal_cap: cap };
    }
    if (purpose === "SOURCE_SENSITIVITY") {
      return { purpose, study_key: studyKey.trim() || "cohort-v1" };
    }
    return { purpose: "ROUND", scope_ids: scopes, pair_ids: selectedPairs, proposal_cap: cap };
  }

  return <div className="stack" style={{ gap: 12 }}>
    {notice && <output className="panel">{notice}</output>}
    {Boolean(task.error) && <div role="alert" className="panel">{String(task.error)}</div>}

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>Sealed Quote Builder</h2>
        <span className="badge">Single-sim only · Max conc 3 · ZERO auto-submit</span>
      </div>
      <div className="row wrap" style={{ gap: 10 }}>
        <label className="stack" style={{ gap: 4 }}>
          <small>Purpose</small>
          <select value={purpose} onChange={e => setPurpose(e.target.value as typeof purpose)}>
            <option value="ROUND">ROUND (simulate pairs)</option>
            <option value="SELECTION_PREVIEW">SELECTION_PREVIEW (check &ge;10 count)</option>
            <option value="SOURCE_SENSITIVITY">SOURCE_SENSITIVITY (0 spend local)</option>
          </select>
        </label>
        {purpose === "SOURCE_SENSITIVITY" ? <label className="stack" style={{ gap: 4 }}>
          <small>Study Key</small>
          <input value={studyKey} onChange={e => setStudyKey(e.target.value)} />
        </label> : <label className="stack" style={{ gap: 4 }}>
          <small>Proposal / Preview Cap</small>
          <input type="number" min={1} max={100} value={cap} onChange={e => setCap(Math.max(1, Number(e.target.value) || 1))} style={{ width: 100 }} />
        </label>}
        <div className="grow" />
        <button className="primary" disabled={task.busy || !runId} onClick={() => void task.run(async () => {
          setNotice("");
          const q = await superApi.quote(runId, revision, buildSelection(), projectId);
          setQuote(q);
          setNotice(`Sealed quote ${str(q.quote_id).slice(0, 12)} ready=${String(q.ready ?? true)}.`);
          onRefresh();
        })}>Generate Sealed Quote</button>
      </div>
      <small>
        Selected pairs: <strong>{selectedPairs.length}</strong> · Staged selections: <strong>{selComponents.length}</strong> · Scopes: <strong>{scopes.length}</strong> · Revision: <strong>{revision}</strong>
      </small>
      {activeQuote && <div className="panel stack" style={{ gap: 6, background: "rgba(128,128,128,0.06)" }}>
        <div className="row wrap">
          <strong>Quote <code>{quoteId.slice(0, 14)}</code></strong>
          <Badge value={str(activeQuote.purpose || purpose)} />
          <small>Seal: <code>{seal.slice(0, 16)}…</code></small>
        </div>
        <div className="row wrap" style={{ gap: 16, fontSize: 13 }}>
          <span>Total pairs: <strong>{num(activeQuote.total_pairs) ?? 0}</strong></span>
          <span>Cache hits: <strong>{num(activeQuote.cache_hits) ?? 0}</strong></span>
          <span>Fresh BRAIN calls: <strong>{num(activeQuote.fresh) ?? 0}</strong></span>
          <span>Excluded: <strong>{num(activeQuote.excluded) ?? 0}</strong></span>
          <span>Preview calls: <strong>{num(activeQuote.preview_calls) ?? 0}</strong></span>
        </div>
        {Array.isArray(activeQuote.blockers) && activeQuote.blockers.length > 0 &&
          <small className="fail">Blockers: {activeQuote.blockers.map(String).join(", ")}</small>}
      </div>}
    </section>

    <section className="panel stack" style={{ gap: 10 }}>
      <h3 style={{ margin: 0 }}>Human-Reviewed Run Controls</h3>
      <div className="row wrap" style={{ gap: 8 }}>
        <button className="primary" disabled={task.busy || !quoteId || !seal} onClick={() => void task.run(async () => {
          const op = purpose === "SELECTION_PREVIEW" ? "preview" : "start";
          if (op === "preview") {
            await superApi.previewSelections(runId, revision, quoteId, seal, projectId);
            setNotice("Selection preview started.");
          } else {
            await superApi.start(runId, revision, quoteId, seal, projectId);
            setNotice("SuperAlpha round start requested.");
          }
          onRefresh();
        })}>Approve &amp; Start Quoted Action</button>
        <button disabled={task.busy || state !== "RUNNING"} onClick={() => void task.run(async () => {
          await superApi.pause(runId, revision, projectId);
          setNotice("Pause requested.");
          onRefresh();
        })}>Pause</button>
        <button disabled={task.busy || !["PAUSED", "WAITING_AUTH"].includes(state)} onClick={() => void task.run(async () => {
          await superApi.resume(runId, revision, quoteId && seal ? { quote_id: quoteId, seal } : undefined, projectId);
          setNotice("Resume requested.");
          onRefresh();
        })}>Resume</button>
        <button disabled={task.busy || ["STOPPED", "COMPLETED"].includes(state)} onClick={() => void task.run(async () => {
          await superApi.stop(runId, revision, projectId);
          setNotice("Stop requested (receipts retained).");
          onRefresh();
        })}>Stop</button>
        {reconcileReceipt && <button disabled={task.busy} onClick={() => void task.run(async () => {
          await superApi.reconcile(runId, revision, str(reconcileReceipt.id), projectId);
          setNotice("Read-only receipt reconciliation executed.");
          onRefresh();
        })}>Reconcile {display(str(reconcileReceipt.id).slice(0, 10))}</button>}
        <button className="quiet" onClick={() => ask(
          `Load wqb-master-super playbook, inspect SuperAlpha run ${runId} (rev ${revision}), propose the best next quote and queue it via ace_lab_super_propose_* for my review.`
        )}>Ask Agent to Propose</button>
      </div>
    </section>
  </div>;
}
