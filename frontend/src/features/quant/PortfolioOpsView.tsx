import { useContext, useState, type ReactNode } from "react";
import { SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { post } from "../../lib/api";
import { batchSelection, selectionLabel, SubmissionStatus } from "../../lib/submission";
import { object, rows, str, studioPost, type Row } from "../../lib/studioApi";
import { AlphaDatabase, AlphaRankingsPanel } from "./AlphaRankingsPanel";
import { Card, display, Properties, Sections, Table, useStudio, useTask, type Columns, type QuantProps, type SectionProps } from "./shared";

const tabs = { rankings: "Alpha Rankings", database: "Alpha Database", quality: "Quality Guards & Radar", ops: "Ops Center & Overfit",
  submission: "Submission Hub", gates: "Gates & Bridge" };

function Report({ title, path, columns }: { title: string; path: string; columns?: Columns }) {
  const resource = useStudio(path);
  return <Card title={title} resource={resource}>
    {columns ? <Table data={rows(resource.data)} columns={columns} /> : <Properties data={resource.data} />}
  </Card>;
}

function Quality({ query }: { query: string }) {
  return <>
    <Report title="Quality policy" path={"quality-guards/policy" + query} />
    <Report title="Dead cores" path={"quality-guards/dead-cores" + query}
      columns={{ core_preview: "Core", status: "Status", attempt_count: "Attempts", reason: "Reason", expires_at: "Expires" }} />
    <Report title="Field blacklist" path={"quality-guards/field-blacklist" + query}
      columns={{ field_name: "Field", status: "Status", reason: "Reason", expires_at: "Expires" }} />
    <Report title="Radar snapshots" path={"quality-guards/radar/snapshots" + query}
      columns={{ direction_key: "Direction", signal: "Signal", dsi: "DSI", as_of: "As of" }} />
  </>;
}

function toIsoMicros(ms: number) {
  return new Date(ms).toISOString().replace(/\.(\d{3})Z$/, ".$1000Z");
}

function Ops({ query }: { query: string }) {
  const [period] = useState(() => {
    const end = Date.now();
    return new URLSearchParams({ from: toIsoMicros(end - 30 * 86400000), to: toIsoMicros(end) });
  });
  const roi = useStudio("ops-center/knowledge/cost-roi" + query + "&" + period);
  const branches = Object.entries(object(object(roi.data).branches)).map(([branch, data]) => ({ branch, ...object(data) }));
  return <>
    <Report title="Operations policy" path="ops-center/policy" />
    <Report title="Correlation queue" path={"ops-center/correlation-queue" + query}
      columns={{ alpha_id: "Alpha", check_kind: "Check", position: "Position", priority: "Priority", status: "Status" }} />
    <Report title="Overfit reports" path={"ops-center/overfit/reports" + query}
      columns={{ campaign_ref: "Campaign", alpha_id: "Alpha", status: "Status", "results.dsr.value": "DSR",
        "results.dsr.verdict": "DSR verdict", "results.pbo.value": "PBO", "results.pbo.verdict": "PBO verdict" }} />
    <Card title="Cost ROI · Last 30 days" resource={roi}>
      <Table data={branches} columns={{ branch: "Branch", simulation_count: "Simulations", tokens: "Tokens",
        survivor_count: "Survivors", "metrics.sims_per_survivor.value": "Sims / survivor",
        "metrics.cost_per_survivor.value": "Cost / survivor", "metrics.cost_per_survivor.unit": "Unit",
        accepted_alpha_count: "Accepted" }} />
    </Card>
  </>;
}

function Submission({ query, region, projectId, ask }: Pick<QuantProps, "ask"> & {
  query: string; region: string; projectId: string;
}) {
  const staging = useStudio("submission-hub/staging" + query);
  const classifications = useStudio("submission-hub/classifications" + query);
  const reviews = useStudio("submission-hub/review" + query);
  const submitStatus = useContext(SubmissionStatus);
  const batches = rows(reviews.data).map(batch => ({ ...batch, alphas: selectionLabel(batchSelection(batch)) }));
  const task = useTask();
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [confirming, setConfirming] = useState("");
  const items = rows(staging.data);
  const chosen = items.filter(r => r.status === "STAGED" && selected.includes(str(r.id)));
  const ids = [...new Set(chosen.map(r => str(r.alpha_id)))];
  const disabled = task.busy || !ids.length;

  function preview() {
    setNotice("");
    setConfirming("");
    void task.run(async () => {
      const batch = object(await studioPost("submission-hub/review/preview", { region, selected_alpha_ids: ids }));
      setNotice(`Review ${display(batch.id)} · ${display(batch.status)}. Check the batch in Reviews.`);
      setSelected([]);
      reviews.refresh();
    });
  }

  function reviewAction(batch: Row, action: "dispatch" | "reconcile") {
    setNotice("");
    setConfirming("");
    void task.run(async () => {
      try {
        const path = `/projects/${encodeURIComponent(projectId)}/submission-hub/review/${encodeURIComponent(str(batch.id))}`;
        const result = await post<Row>(path + "/" + action, action === "dispatch" ? {
          batch_hash: batch.batch_hash, pool_hash: batch.pool_hash, human_confirmed: true,
        } : undefined);
        setNotice(`Batch ${display(batch.id)} · ${display(result.status)}`);
      } finally {
        reviews.refresh();
        staging.refresh();
      }
    });
  }

  return <>
    <div className="human" role="note">{submitStatus} · Review the selected alphas and blockers first. Reconcile uncertain results before retrying.</div>
    <SessionRequiredBanner error={task.error} />
    {notice && <output>{notice}</output>}
    <Card title="Staging list" resource={staging}>
      <div className="row wrap">
        <button disabled={disabled} onClick={preview}>Create Review Preview</button>
        <button disabled={disabled} onClick={() => ask(
          `Use ace_lab_hub_overview to verify the ${region} staging list for ${ids.join(", ")}. ` +
          "Keep tracks separate. Check correlations, description, applicable PP budget and quota. " +
          "If ready, queue ace_lab_hub_propose_review in Approvals. Wait for human approval. Do not dispatch."
        )}>Ask Agent Prepare Batch</button>
        <span>{ids.length} selected</span>
      </div>
      <Table data={items} columns={{ alpha_id: "Alpha", track: "Track", status: "Status", priority_order: "Priority", pyramid: "Pyramid" }}
        actions={r => <input type="checkbox" aria-label={"Select " + display(r.alpha_id)}
          disabled={task.busy || r.status !== "STAGED" || !str(r.id) || !str(r.alpha_id)}
          checked={r.status === "STAGED" && selected.includes(str(r.id))}
          onChange={() => setSelected(current => current.includes(str(r.id))
            ? current.filter(id => id !== r.id) : [...current, str(r.id)])} />} />
    </Card>
    <Report title="Pyramid matrix" path={"submission-hub/pyramids" + query}
      columns={{ pyramid: "Group", status: "Status", submitted: "Submitted", staged: "Staged", total: "Total", pyramid_multiplier: "Multiplier" }} />
    <Card title="Classifications" resource={classifications}>
      <Table data={rows(classifications.data)} columns={{ alpha_id: "Alpha", combined_label: "Classification", evaluated_at: "Evaluated" }}
        actions={r => <form className="row" onSubmit={event => {
          event.preventDefault();
          const track = new FormData(event.currentTarget).get("track");
          setNotice("");
          void task.run(async () => {
            await studioPost("submission-hub/staging", { classification_id: str(r.id), track });
            setNotice("Staged " + display(r.alpha_id) + " for manual review.");
            staging.refresh();
          });
        }}>
          <select aria-label={"Track for " + display(r.alpha_id)} name="track">
            <option>REGULAR</option><option>POWER_POOL</option><option>ATOM</option>
          </select>
          <button disabled={task.busy || !str(r.id)}>Stage</button>
        </form>} />
    </Card>
    <Card title="Reviews" resource={reviews}>
      <Table data={batches} columns={{ id: "Batch", status: "Status", alphas: "Alphas", brain_day: "BRAIN day", daily_submit_cap: "Daily cap" }}
        actions={batch => {
          const key = JSON.stringify([batch.id, batch.batch_hash, batch.pool_hash]);
          const sealed = batch.status === "SEALED" && str(batch.alphas) && str(batch.id) && str(batch.batch_hash) && str(batch.pool_hash);
          return <div className="submission-summary">
            {rows(batch.blockers).map((b, i) => <p className="warn" key={i}>{display(b.message || b.code)}</p>)}
            {sealed && confirming === key ? <>
              <strong className="submission-warn">Send {display(batch.alphas)} to BRAIN ({region})?</strong>
              <code>Batch hash {str(batch.batch_hash)}</code>
              <code>Pool hash {str(batch.pool_hash)}</code>
              <button className="submission-warn" disabled={task.busy} onClick={() => reviewAction(batch, "dispatch")}>Confirm Final Dispatch</button>
              <button onClick={() => setConfirming("")}>Cancel</button>
            </> : <>
              <button disabled={task.busy || !sealed} onClick={() => setConfirming(key)}>Dispatch to BRAIN</button>
              <button disabled={task.busy || !str(batch.id)} onClick={() => reviewAction(batch, "reconcile")}>Reconcile</button>
            </>}
          </div>;
        }} />
    </Card>
    <Report title="History" path={"submission-hub/history" + query}
      columns={{ created_at: "Created", event_type: "Event", alpha_id: "Alpha", status: "Status", reason: "Reason" }} />
  </>;
}

export function PortfolioOpsView({ section = "rankings", choose, children, projectId, ...props }: QuantProps & SectionProps & { children: ReactNode; projectId: string }) {
  const { ctx } = props;
  const query = "?region=" + encodeURIComponent(ctx.region);
  return <div className="stack quant">
    <header><small>{ctx.region} · Governance</small><h1>Portfolio &amp; Ops</h1></header>
    <Sections tabs={tabs} section={section} choose={choose} />
    {section === "rankings" ? <AlphaRankingsPanel {...props} />
      : section === "database" ? <AlphaDatabase />
      : section === "gates" ? children : section === "submission" ? <Submission key={projectId + query} query={query} region={ctx.region} projectId={projectId} ask={props.ask} />
      : section === "ops" ? <Ops query={query} /> : <Quality query={query} />}
  </div>;
}
