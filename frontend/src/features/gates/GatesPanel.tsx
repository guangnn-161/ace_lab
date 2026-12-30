import { useState } from "react";
import { post, useAction, useEvents, useResource } from "../../lib/api";
import { gates, type Bridge, type BridgeFeedback, type PendingWrite, type GateRun, type ResearchItem } from "../../lib/types";
import { rows, str } from "../../lib/studioApi";

function GateChecks({ json }: { json: string }) {
  try {
    const checks = rows(JSON.parse(json) as unknown);
    if (!checks.length) return <tr><td colSpan={4}>No check details available.</td></tr>;
    return <>{checks.map((c, index) => <tr key={index}>
      <td>{str(c.name) || "—"}</td>
      {[c.value, c.threshold].map((v, i) => <td key={i} className={typeof v === "number" ? "numeric" : ""}>
        {v == null ? "—" : JSON.stringify(v)}</td>)}
      <td className={c.ok === true ? "pass" : "fail"}>{c.ok === true ? "Pass" : str(c.note) || (c.ok === false ? "Fail" : "—")}</td>
    </tr>)}</>;
  } catch {
    return <tr><td colSpan={4} role="alert">Unable to read gate checks.</td></tr>;
  }
}

const bridgeTools = ["radar_status", "catalog_search", "alpha_dossier", "staging_summary", "preflight_check",
  "job_status", "cost_roi_summary", "playbook_query"];
const guidance: Record<string, string> = {
  bridge_offline: "Check that the embedded Quant Engine is running.",
  bridge_contract: "The response did not match the expected Quant Engine format.",
  bridge_forbidden: "Only approved read-only tools are available. Set the region separately.",
  bridge_auth: "Check the backend bridge credentials.",
  bridge_timeout: "The local bridge timed out. Try again.",
};

function BridgeConsole({ bridge, probe }: { bridge?: Bridge; probe: () => void }) {
  const [result, setResult] = useState("");
  const { run, error, busy } = useAction();
  const code = error.split(" · ")[0] || bridge?.detail;
  return <section className="panel stack">
    <div className="row wrap"><h2 className="grow">Quant Engine · Read-only</h2>
      <span className="badge">{bridge?.status ?? "Checking"}</span><button onClick={probe}>Recheck</button>
    </div>
    <code>{bridge?.url} {bridge?.latency_ms != null && bridge.latency_ms + " ms"}</code>
    <form className="stack" onSubmit={e => {
      e.preventDefault();
      const { tool, region, params } = Object.fromEntries(new FormData(e.currentTarget));
      setResult("");
      void run(async () => {
        const response = await post("/bridge/katyusha/query", { tool, region, params: JSON.parse(String(params)) });
        setResult(JSON.stringify(response, null, 2));
      });
    }}>
      <div className="row wrap">
        <select name="tool" aria-label="Read-only tool" className="grow">{bridgeTools.map(t =>
          <option key={t}>katyusha_{t}</option>)}</select>
        <input aria-label="Region" name="region" defaultValue="USA" size={6} required />
        <button disabled={busy}>Query</button>
      </div>
      <label>Parameters · JSON<textarea name="params" defaultValue="{}" /></label>
    </form>
    {code && <div role="alert">{error || code} {guidance[code]}</div>}
    {result && <pre>{result}</pre>}
  </section>;
}

function Receipts({ rows, feedback }: { rows: PendingWrite[]; feedback?: BridgeFeedback }) {
  const receipts = rows.flatMap(row => row.receipt ? [row.receipt] : []).reverse();
  const current = rows.find(row => row.id === feedback?.pending_id);
  const denied = feedback && "code" in feedback && current?.status === "pending";
  if (feedback && "status" in feedback && current?.status === "pending" && !current.receipt)
    receipts.unshift(feedback);
  if (!denied && !receipts.length) return null;
  return <section className="panel stack">
    <h2>Studio approvals</h2>
    {denied && <div role="alert">Studio policy denied this action. {current.title} remains pending.
      Check the corresponding policy in Studio Ops Center before retrying.</div>}
    {receipts.map(receipt => {
      const remote = "request_id" in receipt;
      const region = remote ? receipt.region : receipt.payload.region;
      return <article className="receipt" key={receipt.pending_id}>
        <div className="row wrap">
          <b className="grow">{remote ? receipt.action : "Local draft"}{region && " · " + region}</b>
          <span className={"badge " + (receipt.status === "dispatched" ? "pass" : "")}>{receipt.status}</span>
        </div>
        <p>{receipt.status === "undone" ? remote ? "Undone locally. Studio delivery still stands." : "Local draft undone."
          : remote ? "Delivered to Studio." : "Staged locally. Nothing sent to Studio."}</p>
        <code>Pending ID · {receipt.pending_id}</code>
        {remote && <code>Request ID · {receipt.request_id}</code>}
        <details><summary>{remote ? "Studio response" : "Draft payload"}</summary>
          <pre>{JSON.stringify(remote ? receipt.response : receipt.payload, null, 2)}</pre>
        </details>
      </article>;
    })}
  </section>;
}

type Props = {
  rows: PendingWrite[]; feedback?: BridgeFeedback;
  pid: string; selected: string | null; select: (id: string) => void;
  bridge?: Bridge; probe: () => void; revision: number;
};

export function GatesPanel({ pid, selected, select, bridge, probe, revision, rows, feedback }: Props) {
  const path = "/projects/" + pid + "/research-items";
  const items = useResource<ResearchItem[]>(path, revision);
  const item = items.data?.find(i => i.id === selected);
  const [payload, setPayload] = useState("{}");
  const [result, setResult] = useState<GateRun>();
  const { run, error, busy } = useAction();
  useEvents(e => {
    if (e.project_id === pid && e.event === "gate.completed" && selected === e.data.research_item_id)
      setResult(e.data);
  });

  return <div className="stack">
    <header><small>Research governance</small><h1>Gates & Bridge</h1></header>
    <section className="panel stack">
      <details open={!items.data?.length}>
        <summary>New research item</summary>
        <form className="stack" onSubmit={event => {
          event.preventDefault();
          const form = event.currentTarget;
          const fields = Object.fromEntries([...new FormData(form)].filter(([, value]) => value));
          void run(async () => {
            const created = await post<ResearchItem>(path, fields);
            items.refresh();
            select(created.id);
            form.reset();
            form.closest("details")?.removeAttribute("open");
          });
        }}>
          <div className="row">
            <select name="kind" aria-label="Item type">{["hypothesis", "idea", "note", "lesson"].map(k => <option key={k}>{k}</option>)}</select>
            <input className="grow" name="title" placeholder="Title" aria-label="Title" required maxLength={200} />
          </div>
          <textarea name="body" required placeholder="Research claim and supporting evidence" aria-label="Claim" />
          <div className="row"><input className="grow" name="horizon" placeholder="Horizon" aria-label="Horizon" />
            <input className="grow" name="benchmark" placeholder="Benchmark" aria-label="Benchmark" /></div>
          <input name="falsification_rule" placeholder="What would disprove the claim?" aria-label="Falsification rule" />
          <button disabled={busy} className="primary">Create item</button>
        </form>
      </details>
      <div role="alert">{error || items.error}</div>
      {items.data?.map(i => <button key={i.id} className="list-row" onClick={() => select(i.id)} aria-pressed={item === i}>
        <b className="grow">{i.title}</b><span>{i.kind}</span>
        <span className={"badge " + i.verdict} title="Machine verdict">{i.verdict ?? "Untested"}</span>
      </button>)}
      {item && <>
        <p>{item.body}</p>
        <label>Gate inputs · JSON<textarea value={payload} onChange={e => setPayload(e.target.value)} /></label>
        <div className="row wrap">{gates.map(gate => <button key={gate} disabled={busy} onClick={() => run(async () => {
          setResult(await post<GateRun>(`/research-items/${item.id}/gates/${gate}`, { payload: JSON.parse(payload) }));
          items.refresh();
        })}>{gate}</button>)}</div>
        {result?.research_item_id === item.id && <>
          <div className="row"><b>{result.gate_name}</b>
            <span className={result.passed ? "badge pass" : "badge fail"}>{result.passed ? "Pass" : "Fail"}</span>
            <time>{new Date(result.ran_at).toLocaleString()}</time>
          </div>
          <div className="scroll"><table>
            <thead><tr><th>Check</th><th>Value</th><th>Threshold</th><th>Result</th></tr></thead>
            <tbody><GateChecks json={result.checks_json} /></tbody>
          </table></div>
        </>}
      </>}
    </section>
    <Receipts rows={rows} feedback={feedback} />
    <BridgeConsole bridge={bridge} probe={probe} />
  </div>;
}
