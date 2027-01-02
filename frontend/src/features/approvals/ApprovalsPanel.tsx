import { useState } from "react";
import { patch, post, RequestError, useAction, useEvents, useResource } from "../../lib/api";
import { studioFetch } from "../../lib/studioApi";
import { batchSelection, selectionLabel, submissionStatus } from "../../lib/submission";
import type {
  AutoApproveLogEntry, AutoApprovePolicy, AutoApprovePreset, AutoApproveRules, AutoApproveState, AutoApproveSweepResult,
  BridgeFeedback, PendingWriteReceipt, PendingWrite, Permission, SubmissionBatch,
} from "../../lib/types";

type Props = { feedback: (value?: BridgeFeedback) => void; pid: string; rows: PendingWrite[]; refresh: () => void; revision: number };

const rules = [
  ["local_writes", "Local Writes"], ["zero_spend_quant", "0-Spend Quant & Prep"], ["paid_simulations", "Paid BRAIN Sims"],
] as const;
type PolicyPatch = Partial<Pick<AutoApprovePolicy, "enabled" | "preset" | "allow_bot_submit" | "daily_submit_cap"
  | "max_sims_per_approval" | "max_daily_auto_sims">> & { rules?: Partial<AutoApproveRules> };

type CapDraft = string | null | undefined;

function LocalCap({ label, saved, draft, change, disabled }: {
  label: string; saved: number | null; draft: CapDraft; change: (next: CapDraft) => void; disabled: boolean;
}) {
  const value = draft === undefined ? saved : draft;
  return <div className="stack" style={{ gap: 4, flex: "1 1 100px", minWidth: 0 }}>
    <label style={{ flex: "none" }}>{label}
      {value === null ? <small>Unlimited (local)</small> :
        <input type="number" required min={0} step={1} disabled={disabled} value={value}
          onChange={e => change(e.target.value === String(saved) ? undefined : e.target.value)} />}
    </label>
    <label className="row" style={{ flex: "none" }}>
      <input type="checkbox" style={{ width: "auto" }} aria-label={label + " unlimited"} checked={value === null} disabled={disabled}
        onChange={e => change(e.target.checked ? (saved === null ? undefined : null)
          : saved === null ? "0" : undefined)} />
      Unlimited
    </label>
  </div>;
}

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
  const [reviewing, setReviewing] = useState<{ id: string; alphas: string }>();
  const { run, busy, error } = useAction();
  const killSwitch = useAction();
  const [perApproval, setPerApproval] = useState<CapDraft>();
  const [daily, setDaily] = useState<CapDraft>();
  const [submitCap, setSubmitCap] = useState<string>();
  const validCap = submitCap !== undefined && /^\d+$/.test(submitCap) && Number.isSafeInteger(Number(submitCap));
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
      if (changes.daily_submit_cap !== undefined) setSubmitCap(undefined);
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
      <div className="stack auto-approve-submit">
        <label className="row">
          <input type="checkbox" checked={policy.allow_bot_submit ?? false}
            disabled={saving || policy.bot_submit_global_locked || (!policy.allow_bot_submit && submitCap !== undefined)}
            onChange={e => updatePolicy({ allow_bot_submit: e.target.checked })} />
          Allow Bot Auto-Submit
        </label>
        <b role="status">{submissionStatus(policy)}</b>
        {policy.bot_submit_global_locked ? <span>Global policy blocks bot submissions and disables this switch.</span>
          : policy.bot_submit_global_enabled && <span>Global opt-in applies even when this project switch is off.</span>}
        <span>With Auto-Approve active, the bot can submit to BRAIN without further confirmation.
          Only alphas with fresh official all-PASS checks qualify. The daily cap applies and the kill switch aborts bot dispatch.</span>
        <form className="row wrap" onSubmit={e => {
          e.preventDefault();
          if (!saving && validCap) updatePolicy({ daily_submit_cap: Number(submitCap) });
        }}>
          <label className="grow">Daily submit cap
            <input type="number" required min={0} step={1} max={Number.MAX_SAFE_INTEGER} disabled={saving}
              value={submitCap ?? policy.daily_submit_cap ?? ""} placeholder="Batch cap applies"
              aria-invalid={submitCap !== undefined && !validCap}
              onChange={e => setSubmitCap(e.target.value === String(policy.daily_submit_cap) ? undefined : e.target.value)} />
          </label>
          {submitCap !== undefined && <button disabled={saving || !validCap}>Save submit cap</button>}
        </form>
        {submitCap !== undefined && !validCap
          ? <span role="alert">Enter a whole number from 0 to {Number.MAX_SAFE_INTEGER}.</span>
          : <span>0 blocks all submissions through the Hub. Save changes before opting in.</span>}
      </div>
      <div className="auto-approve-meter">
        <form className="row wrap" onSubmit={e => {
          e.preventDefault();
          if (saving || (perApproval === undefined && daily === undefined)) return;
          updatePolicy({
            ...(perApproval !== undefined && { max_sims_per_approval: perApproval === null ? null : Number(perApproval) }),
            ...(daily !== undefined && { max_daily_auto_sims: daily === null ? null : Number(daily) }),
          });
        }}>
          <LocalCap label="Max/Approval" saved={policy.max_sims_per_approval} draft={perApproval}
            change={setPerApproval} disabled={saving} />
          <LocalCap label="Daily Cap" saved={policy.max_daily_auto_sims} draft={daily}
            change={setDaily} disabled={saving} />
          {(perApproval !== undefined || daily !== undefined) && <button disabled={saving}>Save Caps</button>}
        </form>
        <span>Today (UTC) · {usage.auto_sims_used}{policy.max_daily_auto_sims !== null && ` / ${policy.max_daily_auto_sims}`} sims · {usage.auto_approved_count} auto-approved</span>
        {policy.max_daily_auto_sims !== null && policy.max_daily_auto_sims > 0 &&
          <progress aria-label="Daily auto-approved simulations" value={usage.auto_sims_used} max={policy.max_daily_auto_sims} />}
        <small>BRAIN quota/rate limits apply. Credentials, security, scope changes, external costs and destructive actions require human approval.</small>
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
      const confirming = final && reviewing?.id === row.id;
      const summary = {
        Action: parsed.action, Alphas: params.alpha_id ?? params.alpha_ids ?? params.selected_alpha_ids,
        Track: params.track, Region: params.region, Batch: params.batch_id, "Batch hash": params.batch_hash,
        "Pool hash": params.pool_hash, Rationale: params.rationale ?? params.idea_rationale,
        "Daily cap": params.daily_submit_cap ?? params.daily_cap, Priority: params.priority_order,
        Classification: parsed.action === "classify_and_stage" ? (params.live_classify === false ? "Local" : "Live") : undefined,
      };
      return <section className="panel stack" key={row.id}>
      {final && <strong className="submission-warn">FINAL BRAIN SUBMISSION · {submissionStatus(policy)}</strong>}
      <div className="row wrap"><b className="grow">{row.title}</b>
        {isMaster && <span className="badge">{row.kind === "super_proposal" ? "SuperAlpha" : "Master Regular"}</span>}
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
      {confirming && <p className="warn">Sealed batch · {reviewing.alphas}. Final dispatch sends these alphas to BRAIN and cannot be undone here.</p>}
      <div className="row wrap">{(confirming ? ["Approve"] : row.status === "pending" ? ["Approve", "Reject"] : row.status === "approved" && !submission ? ["Undo"] : [])
        .map(action => <button key={action} disabled={busy} className={action === "Approve" ? (final ? "submission-warn" : "primary") : ""}
          onClick={() => run(async () => {
            setReviewing(undefined);
            if (final && action === "Approve" && !confirming) {
              // Agent-provided labels must match the actual sealed batch before confirmation.
              const batch = await studioFetch<SubmissionBatch>("submission-hub/review/" + encodeURIComponent(String(params.batch_id)));
              const ids = params.alpha_ids;
              const selection = batchSelection(batch);
              if (batch.id !== params.batch_id || batch.status !== "SEALED" ||
                  batch.batch_hash !== params.batch_hash || batch.pool_hash !== params.pool_hash ||
                  !Array.isArray(ids) || !ids.length || ids.length !== selection.length ||
                  !selection.every((item, i) => item.alpha_id === ids[i] && (!batch.selection?.length || item.track === params.track)))
                throw new Error("This proposal does not match a sealed batch. Request a fresh preview.");
              setReviewing({ id: row.id, alphas: selectionLabel(selection) });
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
