import { useContext, useState } from "react";
import { SubmissionStatus } from "../../../lib/submission";
import { masterApi, type MasterSelection } from "../../../lib/masterRegularApi";
import { object, rows, str, type Row } from "../../../lib/studioApi";
import { Badge, display, Table, useTask } from "../shared";

export function QuotePanel({
  runId,
  revision,
  state,
  scopeIds,
  selectedCandidates,
  selectedTerms,
  latestQuote,
  receipts,
  projectId,
  refresh,
}: {
  runId: string;
  revision: number;
  state: string;
  scopeIds: string[];
  selectedCandidates: string[];
  selectedTerms: string[];
  latestQuote?: Row;
  receipts: Row[];
  projectId?: string;
  refresh: () => void;
}) {
  const task = useTask();
  const submitStatus = useContext(SubmissionStatus);
  const [proposalCap, setProposalCap] = useState(4);
  const [preflight, setPreflight] = useState<Row>();
  const [quote, setQuote] = useState<Row | undefined>(latestQuote);
  const [notice, setNotice] = useState("");
  const activeQuote = quote ?? latestQuote;

  const selection = (): MasterSelection => ({
    purpose: "ROUND",
    scope_ids: scopeIds.slice(0, 1),
    candidate_ids: selectedCandidates,
    term_ids: selectedTerms,
    proposal_cap: Math.max(1, proposalCap),
  });

  function runPreflight() {
    void task.run(async () => {
      setNotice("");
      const res = await masterApi.preflight(runId, selection(), projectId);
      setPreflight(res);
      setNotice("Local preflight completed (0 external requests).");
    });
  }

  function sealQuote() {
    void task.run(async () => {
      setNotice("");
      const res = await masterApi.quote(runId, revision, selection(), projectId);
      setQuote(res);
      setNotice("Sealed quote created. A quote never spends quota until you click Start.");
      refresh();
    });
  }

  function control(label: string, fn: () => Promise<Row>) {
    void task.run(async () => {
      setNotice("");
      const res = await fn();
      setNotice(`${label}: state=${display(res.state)} · rev=${display(res.revision)}`);
      refresh();
    });
  }

  const qId = str(activeQuote?.quote_id) || str(activeQuote?.id);
  const seal = str(activeQuote?.seal);
  return <div className="stack">
    <section className="panel stack">
      <h2>Preflight &amp; Sealed Quote</h2>
      <div className="row wrap">
        <label className="row">Proposal cap
          <input
            type="number"
            min={1}
            max={100}
            value={proposalCap}
            onChange={e => setProposalCap(Number(e.target.value) || 1)}
            style={{ width: 72 }}
          />
        </label>
        <button disabled={task.busy || !scopeIds.length} onClick={runPreflight}>Run Preflight (0 spend)</button>
        <button className="primary" disabled={task.busy || !scopeIds.length || !["DRAFT", "PAUSED"].includes(state)} onClick={sealQuote}>
          Seal Quote
        </button>
      </div>
      <p>
        Selected: <b>{selectedCandidates.length}</b> candidate(s) · <b>{selectedTerms.length}</b> term(s) ·{" "}
        Scope: <code>{scopeIds[0] ?? "—"}</code>
      </p>
      {task.error !== undefined && <p className="warn" role="alert">{String(task.error instanceof Error ? task.error.message : task.error)}</p>}
      {notice && <output>{notice}</output>}
      {preflight && <div className="stack">
        <div className="row wrap">
          <Badge value={preflight.ready === true ? "PASS" : "BLOCKED"} />
          <span>Cache hits (0 spend): <b>{display(preflight.cache_hits)}</b></span>
          <span>Excluded: <b>{display(preflight.excluded)}</b></span>
          <span>Fresh: <b>{display(preflight.fresh)}</b></span>
          <span>Blockers: {display(preflight.blockers)}</span>
        </div>
        <Table
          data={rows(preflight.items)}
          columns={{ expression: "Expression", outcome: "Outcome", reasons: "Reasons" }}
          empty="No items returned by preflight."
        />
      </div>}
    </section>

    <section className="panel stack">
      <div className="row wrap">
        <h2 className="grow">Execution Controls</h2>
        {qId && <code title={seal}>Quote {qId.slice(0, 8)} · Seal {seal.slice(0, 12)}…</code>}
      </div>
      {activeQuote && <div className="row wrap">
        <span>Purpose: <b>{display(activeQuote.purpose)}</b></span>
        <span>Cache hits: <b>{display(activeQuote.cache_hits)}</b></span>
        <span>Excluded: <b>{display(activeQuote.excluded)}</b></span>
        <span>Fresh: <b>{display(activeQuote.fresh)}</b></span>
        <span>Catalog reqs: <b>{display(activeQuote.catalog_requests)}</b></span>
      </div>}
      <div className="row wrap">
        <button
          className="primary"
          disabled={task.busy || state !== "DRAFT" || !qId || !seal}
          onClick={() => control("Start", () => masterApi.start(runId, revision, qId, seal, projectId))}
        >
          Start Approved Quote
        </button>
        <button
          disabled={task.busy || state !== "RUNNING"}
          onClick={() => control("Pause", () => masterApi.pause(runId, revision, projectId))}
        >
          Pause
        </button>
        <button
          disabled={task.busy || !["PAUSED", "WAITING_AUTH"].includes(state)}
          onClick={() =>
            control("Resume", () =>
              masterApi.resume(
                runId,
                revision,
                state === "PAUSED" && qId && seal ? { quote_id: qId, seal } : undefined,
                projectId,
              ),
            )
          }
        >
          Resume
        </button>
        <button
          disabled={task.busy || ["COMPLETED", "STOPPED", "FAILED"].includes(state)}
          onClick={() => control("Stop", () => masterApi.stop(runId, revision, projectId))}
        >
          Stop
        </button>
      </div>
      <div className="human" role="note">
        Submission Hub · {submitStatus}. These controls run simulations only.
      </div>
    </section>

    <section className="panel stack">
      <h2>Receipts &amp; Recovery ({receipts.length})</h2>
      <Table
        data={receipts}
        columns={{
          id: "Receipt",
          kind: "Kind",
          state: "State",
          remote_ref: "Remote Ref",
          updated_at: "Updated",
        }}
        empty="No physical receipts recorded yet."
        actions={r => {
          const rid = str(r.id);
          return str(r.state) === "RECONCILE_REQUIRED" ? (
            <button
              disabled={task.busy}
              onClick={() => control("Reconcile", () => masterApi.reconcile(runId, revision, rid, projectId))}
            >
              Reconcile (GET only)
            </button>
          ) : <span>{display(object(r).state)}</span>;
        }}
      />
    </section>
  </div>;
}
