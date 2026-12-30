import { useState } from "react";
import { SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { num, object, rows, str, studioFetch, studioPost, type Row } from "../../lib/studioApi";
import { Card, display, metric, Properties, Sections, Table, useStudio, useTask, type QuantProps, type SectionProps } from "./shared";

const tabs = { controller: "Closed-Loop Controller", evolution: "Evolution & Forge", memetic: "Memetic & Campaigns" };
const control = "experiments/control/";
type Props = QuantProps & SectionProps & { active: boolean };

function Funnel({ data }: { data: unknown }) {
  const t = object(data);
  const passed = num(t.passed), rejected = num(t.rejected), eligible = num(t.rescue_eligible);
  const failed = num(t.failed) ?? (rejected != null && eligible != null ? rejected + eligible : undefined);
  const simulated = num(t.simulated) ?? (failed != null && passed != null ? passed + failed : undefined);
  const values = { Simulated: simulated, Failed: failed, Rescued: num(t.rescued), Promoted: num(t.promoted) };
  return <>
    {Object.entries(values).map(([label, value]) => <div className="row bar" key={label}>
      <span>{label}</span><div className="grow">{value != null && simulated != null && simulated > 0 &&
        <i style={{ width: Math.min(100, value * 100 / simulated) + "%" }} />}</div><code>{metric(value)}</code>
    </div>)}
    <p>Passed {metric(passed)} · Rejected {metric(rejected)} · Rescue eligible {metric(eligible)} ·
      Preflight blocked {metric(t.preflight_blocked)}</p>
    <p>Simulated includes passed, rejected and rescue-eligible results. Failed includes the latter two.</p>
    {Array.isArray(t.next_recommended_actions) && <p>Recommended actions · {display(t.next_recommended_actions)}</p>}
  </>;
}

function Controller({ ctx, update, active }: Props) {
  const runs = useStudio(control + "runs", active ? 15000 : 0);
  const list = rows(runs.data, "runs");
  const id = ctx.active_run_id || str(list[0]?.run_id);
  const path = control + encodeURIComponent(id) + "/";
  const triage = useStudio(id ? path + "triage" : "", active ? 15000 : 0);
  const [plan, setPlan] = useState<Row>();
  const task = useTask();
  function select(run: string) { return update(() => ({ active_run_id: run })); }
  function act(endpoint: string, body = {}) {
    void task.run(async () => {
      const result = object(await studioPost(endpoint, body));
      if (endpoint === control + "plan") { setPlan(result); return; }
      if (str(result.run_id)) await select(str(result.run_id));
      runs.refresh();
      triage.refresh();
    });
  }
  return <>
    <details className="panel">
      <summary>Plan / Run · {ctx.region} · D{ctx.delay}</summary>
      <form className="stack" onSubmit={e => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const action = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") ?? "plan";
        act(control + action, { region: ctx.region, delay: ctx.delay, user_fields: ctx.selected_fields,
          user_datasets: ctx.selected_datasets, autonomy_mode: data.get("mode"),
          fresh_budget: Number(data.get("budget")), action_limit: Number(data.get("limit")) });
      }}>
        <div className="row wrap">
          <label>Mode<select name="mode"><option value="evidence_only">Evidence only</option>
            <option value="closed_loop">Closed loop</option></select></label>
          <label>Fresh budget<input type="number" name="budget" required min={0} max={500} defaultValue={10} /></label>
          <label>Action limit<input type="number" name="limit" required min={1} max={500} defaultValue={50} /></label>
        </div>
        <p>Uses {ctx.selected_fields.length} pinned fields and {ctx.selected_datasets.length} datasets. Run can consume simulation budget.</p>
        <div className="row"><button disabled={task.busy} value="plan">Plan</button>
          <button disabled={task.busy} className="primary" value="run">Run</button></div>
        {plan && <Properties data={plan} />}
      </form>
    </details>
    <SessionRequiredBanner error={task.error} />
    <Card title="Controller runs" resource={runs}>
      <Table data={list} columns={{ run_id: "Run", status: "Status", spent: "Spent", budget: "Budget", actions: "Actions" }}
        actions={r => <button aria-pressed={r.run_id === id} onClick={() => select(str(r.run_id))}>Inspect</button>} />
    </Card>
    {id && <Card title={"Triage Funnel · " + id} resource={triage}>
      <Funnel data={triage.data} />
    </Card>}
    {id && <div className="row wrap">{["Resume", "Branch", "Terminate"].map(label =>
      <button key={label} disabled={task.busy} onClick={() => {
        if (label !== "Terminate" || window.confirm("Terminate controller run " + id + "?")) act(path + label.toLowerCase());
      }}>{label}</button>)}</div>}
  </>;
}

async function forgeJob(run: string) {
  // Forge history contains durable run IDs only. Verify the live job before cancellation.
  const candidates = rows(await studioFetch("meta/jobs"), "jobs").filter(r => r.kind === "autopilot" && r.status === "running");
  for (const item of candidates) {
    const job = object(await studioFetch("forge/jobs/" + encodeURIComponent(str(item.id))));
    if (job.run_id === run && job.active === true) return str(item.id);
  }
  throw new Error("No active Forge job found for this run.");
}
function SearchRuns({ forge, active }: { forge: boolean; active: boolean }) {
  const resource = useStudio(forge ? "forge/runs" : "evolution/runs", active ? 15000 : 0);
  const task = useTask();
  function command(r: Row, action: string) {
    void task.run(async () => {
      const run = display(r.run_id ?? r.id);
      if (run === "—") throw new Error("Missing run identifier.");
      const id = encodeURIComponent(run);
      if (!forge) {
        if (!str(r.job_id)) throw new Error("Missing job identifier.");
        await studioPost("evolution/runs/" + id + "/" + action + "?job_id=" + encodeURIComponent(str(r.job_id)));
      } else if (action === "resume") await studioPost("forge/runs/" + id + "/resume");
      else {
        const job = await forgeJob(run);
        const reply = object(await studioPost("forge/jobs/" + encodeURIComponent(job) + "/cancel"));
        if (!reply.cancelled) throw new Error("Forge did not accept cancellation.");
      }
      resource.refresh();
    });
  }
  return <Card title={forge ? "Forge" : "Evolution"} resource={resource}>
    <SessionRequiredBanner error={task.error} />
    {forge && <p>Forge supports checkpoint resume and cancellation. Pause is unavailable.</p>}
    <Table data={rows(resource.data, "runs").map(r => ({ ...r, run_id: r.run_id ?? r.id }))}
      columns={{ run_id: "Run", status: "Status", ...(forge ? { spent: "Spent", budget: "Budget" } : { job_id: "Job" }) }}
      actions={r => <div className="row">
        {(forge ? ["Resume", "Cancel"] : ["Pause", "Resume", "Cancel"]).map(label =>
          <button key={label} disabled={task.busy || (label === "Resume" ? r.status === "running" : r.status !== "running")}
            onClick={() => command(r, label.toLowerCase())}>{label}</button>)}
      </div>} />
  </Card>;
}
function Memetic({ ctx }: Props) {
  const capabilities = useStudio("memetic/capabilities");
  const runs = useStudio("memetic/runs");
  const campaigns = useStudio("ops-center/campaigns?region=" + encodeURIComponent(ctx.region));
  return <>
    <Card title="Memetic capabilities" resource={capabilities}><Properties data={capabilities.data} /></Card>
    <Card title="Memetic runs" resource={runs}><Table data={rows(runs.data, "runs").map(r => ({ ...r, status: r.state ?? r.status }))}
      columns={{ run_id: "Run", status: "Status", dataset: "Dataset", completed: "Completed", rounds: "Rounds" }} /></Card>
    <Card title="Campaigns" resource={campaigns}><Table data={rows(campaigns.data)}
      columns={{ id: "Campaign", region: "Region", state: "State", revision: "Revision" }} /></Card>
  </>;
}
export function AutopilotView(props: Props) {
  return <div className="stack quant">
    <header><small>{props.ctx.region} · Research automation</small><h1>Autopilot &amp; Search</h1></header>
    <Sections tabs={tabs} section={props.section} choose={props.choose} />
    {props.section === "memetic" ? <Memetic {...props} /> : props.section === "evolution" ?
      <><SearchRuns forge={false} active={props.active} /><SearchRuns forge active={props.active} /></> : <Controller {...props} />}
  </div>;
}
