import { useState } from "react";
import { patch, post, RequestError, useAction, useEvents, useResource } from "../../lib/api";
import { rows as records, studioFetch, type Row } from "../../lib/studioApi";
import type {
  AutoApproveLogEntry, AutoApprovePolicy, AutoApprovePreset, AutoApproveRules, AutoApproveState, AutoApproveSweepResult,
  BridgeFeedback, PendingWriteReceipt, PendingWrite, Permission,
} from "../../lib/types";

type Props = { feedback: (value?: BridgeFeedback) => void; pid: string; rows: PendingWrite[]; refresh: () => void; revision: number };

const rules = [
  ["local_writes", "Local Writes"], ["zero_spend_quant", "0-Spend Quant & Prep"], ["paid_simulations", "Paid BRAIN Sims"],
] as const;
type PolicyPatch = Partial<Omit<AutoApprovePolicy, "rules" | "updated_at">> & { rules?: Partial<AutoApproveRules> };

function AutoApproveLog({ entries }: { entries: AutoApproveLogEntry[] }) {
  return <details className="auto-approve-log">
    <summary>Auto-Approve Log ({entries.length})</summary>
    <div>{entries.map((entry, index) => {
      const tone = entry.decision === "approved" ? "pass" : entry.decision === "skipped" ? "warn"
        : entry.decision === "denied" || entry.decision === "error" ? "fail" : "";
      return <div key={entry.at + "-" + index}>
        <div className="row wrap">
          <time dateTime={entry.at}>{new Date(entry.at).toLocaleString()}</time>
          <span className={"badge " + tone}>{entry.decision}</span>
        </div>
        <b>{entry.action ?? entry.kind}</b> · {entry.category}
        {entry.estimated_sims > 0 && <> · {entry.estimated_sims} sims</>}
        <p>{entry.reason}</p>
      </div>;
    })}</div>
  </details>;
}

export function ApprovalsPanel({ pid, rows, refresh, revision, feedback }: Props) {
  const [filter, setFilter] = useState("all");
  const [reviewing, setReviewing] = useState<string>();
  const { run, busy, error } = useAction();
  const killSwitch = useAction();
  const [perApproval, setPerApproval] = useState<string>();
  const [daily, setDaily] = useState<string>();
  const [summary, setSummary] = useState("");
  const path = `/projects/${encodeURIComponent(pid)}/auto-approve`;
  const autoApprove = useResource<AutoApproveState>(path, revision);
  useEvents(event => {
    if (event.event === "auto_approve.updated" && event.data.project_id === pid) autoApprove.refresh();
  });
  const policy = autoApprove.data?.policy;
  const usage = autoApprove.data?.usage_today;
  const recentLog = autoApprove.data?.recent_log ?? [];
  const pendingCount = rows.filter(row => row.status === "pending").length;
  const saving = busy || killSwitch.busy;
  function updatePolicy(changes: PolicyPatch) {
    void run(async () => {
      await patch<AutoApproveState>(path, changes);
      if (changes.max_sims_per_approval !== undefined) setPerApproval(undefined);
      if (changes.max_daily_auto_sims !== undefined) setDaily(undefined);
      refresh();
    });
  }
  function sweep() {
    void run(async () => {
      setSummary("");
      const { approved, skipped, denied, errors } = await post<AutoApproveSweepResult>(path + "/sweep");
      setSummary(`Approved ${approved.length} · Skipped ${skipped.length} · Blocked ${denied.length}` +
        (errors.length ? ` · Errors ${errors.length}` : ""));
      autoApprove.refresh();
      refresh();
    });
  }
  const log = useResource<Permission[]>("/projects/" + pid + "/permission-log", revision);
  const filtered = rows.filter(row => filter === "all" || filter === row.status);
  return <div className="stack rail-content">
    {policy && usage && <section className="panel stack auto-approve-card">
      <div className="row wrap">
        <div className="row wrap">
          <strong>Auto-Approve</strong>
          {policy.kill_switch ? <span className="badge fail">KILL SWITCH</span>
            : policy.enabled ? <span className="badge pass">ACTIVE</span> : <span className="badge">OFF</span>}
        </div>
        <div className="row wrap">
          <button disabled={saving || policy.kill_switch} onClick={() => updatePolicy({ enabled: !policy.enabled })}>
            {policy.enabled ? "Disable" : "Enable"}
          </button>
          <button className="kill-switch-btn" disabled={killSwitch.busy} onClick={() => killSwitch.run(async () => {
            await post<AutoApproveState>(path + "/kill-switch", { active: !policy.kill_switch });
            refresh();
          })}>{policy.kill_switch ? "Release Kill Switch" : "Kill Switch"}</button>
        </div>
      </div>
      <label className="row auto-approve-presets">Preset
        <select aria-label="Auto-approve preset" className="grow" value={policy.preset} disabled={saving}
          onChange={e => updatePolicy({ preset: e.target.value as AutoApprovePreset })}>
          <option value="full_research">Full Research</option>
          <option value="zero_spend">Safe 0-Spend</option>
          <option value="custom">Custom</option>
        </select>
      </label>
      <div className="row wrap auto-approve-rules">
        {rules.map(([key, label]) => <label className="row" key={key}>
          <input type="checkbox" checked={policy.rules[key]} disabled={saving}
            onChange={e => updatePolicy({ rules: { [key]: e.target.checked } })} />
          {label}
        </label>)}
      </div>
      <label className="row auto-approve-locked">
        <input type="checkbox" disabled checked={false} />
        <span>Final BRAIN Submit · <b>ALWAYS MANUAL (ZERO_AUTO_SUBMIT)</b></span>
      </label>
      <div className="auto-approve-meter">
        <form className="row wrap" onSubmit={e => {
          e.preventDefault();
          if (saving || (perApproval === undefined && daily === undefined)) return;
          updatePolicy({
            ...(perApproval !== undefined && { max_sims_per_approval: Number(perApproval) }),
            ...(daily !== undefined && { max_daily_auto_sims: Number(daily) }),
          });
        }}>
          <label>Max/Approval
            <input type="number" required min={0} max={500} disabled={saving} value={perApproval ?? policy.max_sims_per_approval}
              onChange={e => setPerApproval(e.target.value === String(policy.max_sims_per_approval) ? undefined : e.target.value)} />
          </label>
          <label>Daily Cap
            <input type="number" required min={0} max={5000} disabled={saving} value={daily ?? policy.max_daily_auto_sims}
              onChange={e => setDaily(e.target.value === String(policy.max_daily_auto_sims) ? undefined : e.target.value)} />
          </label>
          {(perApproval !== undefined || daily !== undefined) && <button disabled={saving}>Save Caps</button>}
        </form>
        <span>Today: {usage.auto_sims_used} / {policy.max_daily_auto_sims} sims · {usage.auto_approved_count} auto-approved</span>
        <progress aria-label="Daily auto-approved simulations" value={usage.auto_sims_used} max={policy.max_daily_auto_sims || 1} />
      </div>
      {pendingCount > 0 && policy.enabled && !policy.kill_switch &&
        <button disabled={saving} onClick={sweep}>Sweep Pending ({pendingCount})</button>}
      {summary && <output>{summary}</output>}
      <AutoApproveLog entries={recentLog} />
    </section>}
    <div role="alert">{killSwitch.error || error || autoApprove.error || log.error}</div>
    <div className="row"><h2 className="grow">Writes</h2>
      <select aria-label="Status filter" value={filter} onChange={e => setFilter(e.target.value)}>
        {["all", "pending", "approved", "rejected", "undone"].map(value => <option key={value}>{value}</option>)}
      </select>
      <button onClick={refresh}>Refresh</button>
    </div>
    {!filtered.length && <p>No matching writes.</p>}
    {filtered.map(row => {
      let parsed: Record<string, unknown> = {};
      try { parsed = JSON.parse(row.payload_json) as Record<string, unknown>; } catch { parsed = {}; }
      const params = (parsed.params && typeof parsed.params === "object" ? parsed.params : {}) as Record<string, unknown>;
      const isMaster = row.kind === "master_proposal" || row.kind === "super_proposal";
      const submission = row.kind === "submission_proposal";
      const final = submission && parsed.action === "dispatch_review_batch" && row.status === "pending";
      const confirming = final && reviewing === row.id;
      const summary = {
        Action: parsed.action, Alphas: params.alpha_id ?? params.alpha_ids ?? params.selected_alpha_ids,
        Track: params.track, Region: params.region, Batch: params.batch_id, "Batch hash": params.batch_hash,
        "Pool hash": params.pool_hash, Rationale: params.rationale ?? params.idea_rationale,
        "Daily cap": params.daily_cap, Priority: params.priority_order,
        Classification: parsed.action === "classify_and_stage" ? (params.live_classify === false ? "Local" : "Live") : undefined,
      };
      return <section className="panel stack" key={row.id}>
      {final && <strong className="submission-warn">FINAL BRAIN SUBMISSION · HUMAN APPROVAL</strong>}
      <div className="row wrap"><b className="grow">{row.title}</b>
        {isMaster && <span className="badge">{row.kind === "super_proposal" ? "SuperAlpha · ZERO auto-submit" : "Master Regular · ZERO auto-submit"}</span>}
        <span className="badge">{row.status}</span>
        {row.status === "approved" && recentLog.some(entry => entry.pending_id === row.id && entry.decision === "approved") &&
          <span className="badge pass">AUTO-APPROVED</span>}
      </div>
      <small>{row.kind} · {row.author}</small>
      {isMaster && <div className="row wrap" style={{ gap: 8, fontSize: 12, opacity: 0.9 }}>
        {typeof parsed.action === "string" && <span>Action: <code>{parsed.action}</code></span>}
        {typeof params.run_id === "string" && <span>Run: <code>{params.run_id.slice(0, 12)}</code></span>}
        {typeof params.expected_revision === "number" && <span>Rev: <code>{params.expected_revision}</code></span>}
        {typeof params.strategy_id === "string" && <span>Engine: <code>{params.strategy_id}</code></span>}
        {typeof params.quote_id === "string" && <span>Quote: <code>{params.quote_id.slice(0, 12)}</code></span>}
      </div>}
      {submission && <div className="submission-summary">
        {Object.entries(summary).map(([label, value]) => value != null && <div key={label}>
          <b>{label}</b> <code>{Array.isArray(value) ? value.join(", ") : String(value)}</code>
        </div>)}
        {row.receipt && <details><summary>Receipt · {row.receipt.status}</summary>
          <pre>{JSON.stringify(row.receipt, null, 2)}</pre></details>}
      </div>}
      <details open={row.status === "pending" && !isMaster && !submission}><summary>Payload</summary>
        <pre>{JSON.stringify(parsed, null, 2)}</pre>
      </details>
      {isMaster && row.receipt && (() => {
        const rec = row.receipt as unknown as Record<string, unknown>;
        const resp = (rec.response && typeof rec.response === "object" ? rec.response : {}) as Record<string, unknown>;
        return <div className="row wrap" style={{ gap: 10, fontSize: 12, padding: "6px 8px", borderRadius: 6, background: "rgba(22,163,74,0.1)" }}>
          <span>Receipt: <strong>{String(rec.status ?? "—")}</strong></span>
          {typeof resp.state === "string" && <span>State: <code>{resp.state}</code></span>}
          {typeof resp.revision === "number" && <span>Rev: <code>{resp.revision}</code></span>}
          {typeof resp.run_id === "string" && <span>Run: <code>{resp.run_id.slice(0, 12)}</code></span>}
          {typeof rec.review_ref === "string" && <span>Ref: <code>{rec.review_ref.slice(0, 12)}</code></span>}
        </div>;
      })()}
      {confirming && <p className="warn">The sealed batch matches this proposal. Final dispatch sends these alphas to BRAIN and cannot be undone here.</p>}
      <div className="row wrap">{(confirming ? ["Approve"] : row.status === "pending" ? ["Approve", "Reject"] : row.status === "approved" && !submission ? ["Undo"] : [])
        .map(action => <button key={action} disabled={busy} className={action === "Approve" ? (final ? "submission-warn" : "primary") : ""}
          onClick={() => run(async () => {
            setReviewing(undefined);
            if (final && action === "Approve" && !confirming) {
              // Agent-provided labels must match the actual sealed batch before confirmation.
              const batch = await studioFetch<Row>("submission-hub/review/" + encodeURIComponent(String(params.batch_id)));
              const ids = params.alpha_ids;
              const selection = records(batch.selection);
              if (batch.id !== params.batch_id || batch.status !== "SEALED" ||
                  batch.batch_hash !== params.batch_hash || batch.pool_hash !== params.pool_hash ||
                  !Array.isArray(ids) || !ids.length || ids.length !== selection.length ||
                  !ids.every(id => selection.some(item => item.track === params.track && item.alpha_id === id)))
                throw new Error("This proposal does not match a sealed batch. Request a fresh preview.");
              setReviewing(row.id);
              return;
            }
            try {
              const result = await post<{ receipt?: PendingWriteReceipt }>(
                `/pending-writes/${row.id}/${action.toLowerCase()}`);
              if (row.kind === "bridge_proposal") {
                feedback(result.receipt?.pending_id === row.id ? result.receipt : undefined);
              }
              refresh();
            } catch (e) {
              if (e instanceof RequestError && e.envelope.error.code === "bridge_policy_denied")
                feedback({ code: "bridge_policy_denied", pending_id: row.id });
              throw e;
            }
          })}>{final && action === "Approve" ? (confirming ? "Confirm Final Dispatch" : "Review & Approve Submit") : action}</button>)}
        {confirming && <button disabled={busy} onClick={() => setReviewing(undefined)}>Cancel</button>}
      </div>
    </section>; })}
    <h2>Permission log</h2>
    <div className="scroll"><table><thead><tr><th>Tool</th><th>Decision</th><th>Policy</th></tr></thead>
      <tbody>{log.data?.map(entry => <tr key={entry.id}>
        <td>{entry.tool_name}<br /><time>{entry.created_at.slice(11, 19)}</time></td>
        <td className={entry.decision === "allow" ? "pass" : "fail"}>{entry.decision}</td><td>{entry.policy_source}</td>
      </tr>)}</tbody></table></div>
    {!log.data?.length && <p>No permission requests yet.</p>}
  </div>;
}
