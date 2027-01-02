import { useCallback, useContext, useEffect, useState } from "react";
import { SessionContext, SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { SUPER_STRATEGY_IDS, superApi, type SuperDraftInput, type SuperStrategyId } from "../../lib/masterSuperApi";
import { num, rows, scopeLabel, str, studioFetch, type Row } from "../../lib/studioApi";
import type { LocalBudgetDraft } from "../../lib/types";
import { Badge, display, Sections, useTask, type QuantProps, type SectionProps } from "./shared";
import { SuperEnginesMapPanel } from "./super/SuperEnginesMapPanel";
import { SuperEvidencePanel } from "./super/SuperEvidencePanel";
import { SuperQuotePanel } from "./super/SuperQuotePanel";
import { SuperSourceLabPanel } from "./super/SuperSourceLabPanel";
import { SuperStudioPanel } from "./super/SuperStudioPanel";

const TABS: Record<string, string> = {
  studio: "Studio & Pool",
  quote: "Quote & Run",
  engines: "Engines & Map",
  sources: "Source Lab (0 Spend)",
  evidence: "Evidence & Rounds",
};

export function MasterSuperView({
  ctx,
  update,
  ask,
  go,
  projectId,
  section = "studio",
  choose,
  active,
}: QuantProps & SectionProps & { projectId?: string; active: boolean }) {
  const { signIn, revision: sessionRevision } = useContext(SessionContext);
  const task = useTask();
  const [strategies, setStrategies] = useState<Row[]>([]);
  const [runs, setRuns] = useState<Row[]>([]);
  const [detail, setDetail] = useState<Row>();
  const [components, setComponents] = useState<Row[]>([]);
  const [pairs, setPairs] = useState<Row[]>([]);
  const [evaluations, setEvaluations] = useState<Row[]>([]);
  const [mapData, setMapData] = useState<Row>();
  const [manifests, setManifests] = useState<Row[]>([]);
  const [rounds, setRounds] = useState<Row[]>([]);
  const [evidence, setEvidence] = useState<Row[]>([]);
  const [selectedPairs, setSelectedPairs] = useState<string[]>([]);
  const [loadError, setLoadError] = useState<unknown>();
  const [creating, setCreating] = useState(false);
  const [newStrategy, setNewStrategy] = useState<SuperStrategyId>("selection_sweep");
  const [sendCap, setSendCap] = useState(15);
  const [previewCap, setPreviewCap] = useState(20);
  const [unlimitedSends, setUnlimitedSends] = useState(false);
  const [unlimitedPreviews, setUnlimitedPreviews] = useState(false);
  const [maxRounds, setMaxRounds] = useState(3);
  const [selLimit, setSelLimit] = useState(1000);
  const [selHandling, setSelHandling] = useState<"POSITIVE" | "NON_ZERO" | "NON_NAN">("POSITIVE");
  const [version, setVersion] = useState(0);

  const activeRunId = ctx.active_super_run_id || str(runs[0]?.run_id || runs[0]?.id);
  const refresh = useCallback(() => setVersion(v => v + 1), []);

  useEffect(() => {
    if (!active) return;
    let alive = true;
    setLoadError(undefined);
    Promise.all([superApi.strategies(projectId), superApi.runs(projectId)])
      .then(([s, r]) => {
        if (!alive) return;
        setStrategies(rows(s.items));
        setRuns(rows(r.items));
      })
      .catch(err => { if (alive) setLoadError(err); });
    return () => { alive = false; };
  }, [active, projectId, sessionRevision, version]);

  useEffect(() => {
    if (!active || !activeRunId) {
      setDetail(undefined);
      return;
    }
    let alive = true;
    superApi.runDetail(activeRunId, projectId).then(d => { if (alive) setDetail(d); }).catch(err => { if (alive) setLoadError(err); });
    superApi.components(activeRunId, projectId).then(c => { if (alive) setComponents(rows(c.items)); }).catch(() => {});
    superApi.pairs(activeRunId, projectId).then(p => { if (alive) setPairs(rows(p.items)); }).catch(() => {});
    superApi.evaluations(activeRunId, projectId).then(ev => { if (alive) setEvaluations(rows(ev.items)); }).catch(() => {});
    superApi.mapElites(activeRunId, projectId).then(m => { if (alive) setMapData(m); }).catch(() => {});
    superApi.manifests(activeRunId, projectId).then(m => { if (alive) setManifests(rows(m.items)); }).catch(() => {});
    superApi.rounds(activeRunId, projectId).then(rd => { if (alive) setRounds(rows(rd.items)); }).catch(() => {});
    superApi.evidence(activeRunId, projectId).then(ev => { if (alive) setEvidence(rows(ev.items)); }).catch(() => {});
    return () => { alive = false; };
  }, [active, activeRunId, projectId, sessionRevision, version]);

  function selectRun(runId: string) {
    setSelectedPairs([]);
    void update(() => ({ active_super_run_id: runId || null }));
  }

  function createDraft() {
    const draft: LocalBudgetDraft<SuperDraftInput> = {
      project_ref: projectId,
      strategy_id: newStrategy,
      params: {},
      seed: 42,
      send_cap: unlimitedSends ? null : sendCap,
      preview_cap: unlimitedPreviews ? null : previewCap,
      max_rounds: maxRounds,
      scopes: [{
        instrument: ctx.instrument || "EQUITY",
        region: ctx.region || "USA",
        delay: ctx.delay ?? 1,
        universe: ctx.universe || "ILLIQUID_MINVOL1M",
        neutralization: ctx.neutralization || "FAST",
        decay: ctx.decay ?? 10,
        truncation: ctx.truncation ?? 0.08,
        test_period: "P0Y0M0D",
        selection_limit: selLimit,
        selection_handling: selHandling,
      }],
    };
    void task.run(async () => {
      const created = await studioFetch<Row>("master-super/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(projectId && { "X-Ace-Lab-Project-Id": projectId }) },
        body: JSON.stringify({ request_id: crypto.randomUUID(), draft }),
      });
      const rid = str(created.run_id);
      setCreating(false);
      await update(() => ({ active_super_run_id: rid }));
      refresh();
    });
  }

  const revision = num(detail?.revision) ?? 0;
  const activeStrategy = str(detail?.strategy_id);

  return <div className="stack quant" style={{ gap: 12 }}>
    <header className="row wrap" style={{ gap: 10 }}>
      <div className="grow" style={{ minWidth: 220 }}>
        <small>Single-Sim · Conc &le; 3 · &ge; 10 Components</small>
        <h1 style={{ margin: "2px 0 0" }}>Master SuperAlphas</h1>
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <select aria-label="Active SuperAlpha run" value={activeRunId} onChange={e => selectRun(e.target.value)}>
          <option value="">{runs.length ? "Select run…" : "No runs yet"}</option>
          {runs.map(r => {
            const rid = str(r.run_id || r.id);
            return <option key={rid} value={rid}>{rid.slice(0, 10)} · {str(r.state)} · {str(r.strategy_id)}</option>;
          })}
        </select>
        <button onClick={() => setCreating(v => !v)}>{creating ? "Close" : "+ New Run"}</button>
        <button onClick={refresh}>Refresh</button>
        <button onClick={() => go("alpha")}>Launch SuperAlpha Mission</button>
        <button className="primary" onClick={() => ask(
          `Load wqb-master-super playbook, inspect SuperAlpha run ${activeRunId || "(none)"} for ${scopeLabel(ctx)}, validate candidates offline, and recommend the next step.`
        )}>Ask Agent</button>
      </div>
    </header>

    <SessionRequiredBanner error={loadError ?? task.error} retry={signIn} />

    {creating && <section className="panel stack" style={{ gap: 10 }}>
      <h2 style={{ margin: 0 }}>Create Draft SuperAlpha Run (0 BRAIN Spend)</h2>
      <small>Round size depends on staged pairs and remaining sends. BRAIN runs one simulation per request,
        with up to 3 concurrent requests. Set the campaign budget in AI Missions.</small>
      <div className="row wrap" style={{ gap: 10 }}>
        <label className="stack" style={{ gap: 4 }}>
          <small>Engine</small>
          <select value={newStrategy} onChange={e => setNewStrategy(e.target.value as SuperStrategyId)}>
            {SUPER_STRATEGY_IDS.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="stack" style={{ gap: 4 }}><small>Run budget (sims)</small><input type="number" min={0} step={1} disabled={unlimitedSends} value={sendCap} onChange={e => setSendCap(Math.max(0, Math.trunc(Number(e.target.value) || 0)))} style={{ width: 80 }} /></label>
        <label className="row">
          <input type="checkbox" checked={unlimitedSends} onChange={e => setUnlimitedSends(e.target.checked)} />
          Unlimited sends (local)
        </label>
        <label className="stack" style={{ gap: 4 }}><small>Preview Cap</small><input type="number" min={0} step={1} disabled={unlimitedPreviews} value={previewCap} onChange={e => setPreviewCap(Math.max(0, Math.trunc(Number(e.target.value) || 0)))} style={{ width: 80 }} /></label>
        <label className="row">
          <input type="checkbox" checked={unlimitedPreviews} onChange={e => setUnlimitedPreviews(e.target.checked)} />
          Unlimited previews (local)
        </label>
        <label className="stack" style={{ gap: 4 }}><small>Max Rounds</small><input type="number" min={1} step={1} value={maxRounds} onChange={e => setMaxRounds(Number(e.target.value))} style={{ width: 80 }} /></label>
        <label className="stack" style={{ gap: 4 }}><small>Selection Limit</small><input type="number" min={10} max={10000} value={selLimit} onChange={e => setSelLimit(Number(e.target.value))} style={{ width: 90 }} /></label>
        <label className="stack" style={{ gap: 4 }}>
          <small>Handling</small>
          <select value={selHandling} onChange={e => setSelHandling(e.target.value as typeof selHandling)}>
            <option value="POSITIVE">POSITIVE</option>
            <option value="NON_ZERO">NON_ZERO</option>
            <option value="NON_NAN">NON_NAN</option>
          </select>
        </label>
        <div className="grow" />
        <button className="primary" disabled={task.busy} onClick={createDraft}>Create Draft</button>
      </div>
      <small>Scope inherited from ScopeBar: <code>{scopeLabel(ctx)}</code></small>
    </section>}

    {detail && <section className="panel row wrap" style={{ gap: 14, fontSize: 13 }}>
      <Badge value={str(detail.state)} />
      <span>Engine: <strong>{activeStrategy}</strong></span>
      <span>Rev: <strong>{revision}</strong></span>
      <span>Run usage <strong>{display(detail.send_used)} / {detail.send_cap === null ? "Unlimited (local)" : display(detail.send_cap)}</strong></span>
      <span>Preview usage <strong>{display(detail.preview_used)} / {detail.preview_cap === null ? "Unlimited (local)" : display(detail.preview_cap)}</strong></span>
    </section>}

    <Sections tabs={TABS} section={section} choose={choose} />

    {section === "quote" ? <SuperQuotePanel runId={activeRunId} revision={revision} detail={detail}
        selectedPairs={selectedPairs} components={components} projectId={projectId} onRefresh={refresh} ask={ask} />
      : section === "engines" ? <SuperEnginesMapPanel runId={activeRunId} revision={revision}
        activeStrategy={activeStrategy} strategies={strategies} mapData={mapData} projectId={projectId} onRefresh={refresh} />
      : section === "sources" ? <SuperSourceLabPanel runId={activeRunId} revision={revision}
        detail={detail} manifests={manifests} projectId={projectId} onRefresh={refresh} />
      : section === "evidence" ? <SuperEvidencePanel evidence={evidence} rounds={rounds} />
      : <SuperStudioPanel runId={activeRunId} revision={revision} detail={detail}
        components={components} pairs={pairs} evaluations={evaluations} projectId={projectId}
        onRefresh={refresh} selectedPairs={selectedPairs} setSelectedPairs={setSelectedPairs} />}
  </div>;
}
