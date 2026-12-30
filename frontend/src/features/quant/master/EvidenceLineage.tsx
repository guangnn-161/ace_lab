import { useState } from "react";
import { masterApi } from "../../../lib/masterRegularApi";
import { object, rows, str, type Row } from "../../../lib/studioApi";
import { Badge, display, Table, useTask } from "../shared";

export function EvidenceLineage({
  runId,
  evaluations,
  evidence,
  rounds,
  candidates,
  projectId,
}: {
  runId: string;
  evaluations: Row[];
  evidence: Row[];
  rounds: Row[];
  candidates: Row[];
  projectId?: string;
}) {
  const task = useTask();
  const [selectedCandidate, setSelectedCandidate] = useState("");
  const [edges, setEdges] = useState<Row[]>([]);

  function loadLineage(candidateId: string) {
    setSelectedCandidate(candidateId);
    if (!candidateId) {
      setEdges([]);
      return;
    }
    void task.run(async () => {
      const res = await masterApi.lineage(runId, candidateId, projectId);
      setEdges(rows(res.items));
    });
  }

  return <div className="stack">
    <section className="panel stack">
      <h2>Scoped Evaluations ({evaluations.length})</h2>
      <Table
        data={evaluations}
        columns={{
          candidate_id: "Candidate",
          scope_id: "Scope",
          alpha_id: "Alpha",
          status: "Status",
          partition: "Partition",
        }}
        empty="No scoped evaluations yet. `UNSUPPORTED` and `UNTESTED` stay distinct from observed `FAIL`."
      />
    </section>

    <section className="panel stack">
      <h2>Multi-Track Evidence &amp; AC10 Reasons ({evidence.length})</h2>
      <Table
        data={evidence}
        columns={{
          evaluation_id: "Evaluation",
          kind: "Kind",
          recorded_at: "Recorded",
        }}
        empty="No track evidence records yet."
        actions={r => {
          const p = object(r.payload);
          const tracks = object(p.tracks ?? p.track_results);
          return <div className="row wrap">
            {["REGULAR", "POWER_POOL", "ATOM"].map(t => {
              const info = object(tracks[t]);
              return <Badge key={t} value={t + ": " + (info.eligible === true ? "PASS" : info.eligible === false ? "BLOCKED" : "—")} />;
            })}
            {p.ac10_submit_locked === true && <Badge value="AC10 LOCKED" />}
          </div>;
        }}
      />
    </section>

    <section className="panel stack">
      <h2>Rounds &amp; Strategy Transitions ({rounds.length})</h2>
      <Table
        data={rounds}
        columns={{
          round_no: "Round",
          config_version: "Config",
          state: "State",
          started_at: "Started",
          ended_at: "Ended",
        }}
        empty="No rounds executed yet. Idle strategy switches keep history immutable."
      />
    </section>

    <section className="panel stack">
      <div className="row wrap">
        <h2 className="grow">Candidate Lineage</h2>
        <select
          aria-label="Lineage candidate"
          value={selectedCandidate}
          onChange={e => loadLineage(e.target.value)}
        >
          <option value="">Select candidate…</option>
          {candidates.map(c => {
            const id = str(c.candidate_id) || str(c.id);
            return <option key={id} value={id}>{str(c.expression).slice(0, 48) || id}</option>;
          })}
        </select>
      </div>
      {task.error !== undefined && <p className="warn">{display(task.error instanceof Error ? task.error.message : task.error)}</p>}
      <Table
        data={edges}
        columns={{ parent_id: "Parent", child_id: "Child", operation: "Operation", created_at: "Created" }}
        empty={selectedCandidate ? "No lineage edges for this candidate yet." : "Select a candidate to inspect its ancestry."}
      />
    </section>
  </div>;
}
