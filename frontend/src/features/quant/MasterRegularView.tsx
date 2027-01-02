import { useCallback, useContext, useEffect, useState } from "react";
import { SessionContext, SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { masterApi, STRATEGY_IDS, type MasterDraftInput, type StrategyId } from "../../lib/masterRegularApi";
import { num, object, rows, scopeLabel, str, studioFetch, type Row } from "../../lib/studioApi";
import type { LocalBudgetDraft, ResearchTrack } from "../../lib/types";
import { CandidatePool } from "./master/CandidatePool";
import { EvidenceLineage } from "./master/EvidenceLineage";
import { ExplorationFeed } from "./master/ExplorationFeed";
import { ManualOverrideDrawer } from "./master/ManualOverrideDrawer";
import { QuotePanel } from "./master/QuotePanel";
import { StrategySwitcher } from "./master/StrategySwitcher";
import { Badge, display, Sections, useTask, type QuantProps, type SectionProps } from "./shared";
import { SimulateRescueView } from "./SimulateRescueView";

const TABS: Record<string, string> = {
  pool: "Pool",
  quote: "Quote & Run",
  switch: "Engines",
  explore: "Explore",
  evidence: "Evidence",
  history: "History",
};

const TRACKS: ResearchTrack[] = ["REGULAR", "POWER_POOL", "ATOM"];

export function MasterRegularView({
  ctx,
  update,
  ask,
  go,
  projectId,
  section = "pool",
  choose,
  refreshJobs,
  activeJobs,
  active,
}: QuantProps &
  SectionProps & {
    projectId?: string;
    refreshJobs: () => void;
    activeJobs?: Row[];
    active: boolean;
  }) {
  const { signIn, revision: sessionRevision } = useContext(SessionContext);
  const task = useTask();
  const [strategies, setStrategies] = useState<Row[]>([]);
  const [runs, setRuns] = useState<Row[]>([]);
  const [detail, setDetail] = useState<Row>();
  const [candidates, setCandidates] = useState<Row[]>([]);
  const [terms, setTerms] = useState<Row[]>([]);
  const [evaluations, setEvaluations] = useState<Row[]>([]);
  const [evidence, setEvidence] = useState<Row[]>([]);
  const [rounds, setRounds] = useState<Row[]>([]);
  const [selectedCandidates, setSelectedCandidates] = useState<string[]>([]);
  const [selectedTerms, setSelectedTerms] = useState<string[]>([]);
  const [loadError, setLoadError] = useState<unknown>();
  const [creating, setCreating] = useState(false);
  const [newTrack, setNewTrack] = useState<ResearchTrack>(ctx.research_track ?? "REGULAR");
  const [newStrategy, setNewStrategy] = useState<StrategyId>(
    (STRATEGY_IDS.includes(ctx.active_strategy as StrategyId) ? ctx.active_strategy : "staged_batch") as StrategyId,
  );
  const [sendCap, setSendCap] = useState(20);
  const [unlimitedSends, setUnlimitedSends] = useState(false);
  const [catalogCap, setCatalogCap] = useState(10);
  const [maxRounds, setMaxRounds] = useState(3);
  const [overrideOpen, setOverrideOpen] = useState(section === "override");
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (section === "override") setOverrideOpen(true);
  }, [section]);

  const activeRunId = ctx.active_master_run_id || str(runs[0]?.run_id || runs[0]?.id);
  const refresh = useCallback(() => setVersion(v => v + 1), []);

  useEffect(() => {
    if (!active) return;
    let alive = true;
    setLoadError(undefined);
    Promise.all([masterApi.strategies(projectId), masterApi.runs(projectId)])
      .then(([s, r]) => {
        if (!alive) return;
        setStrategies(rows(s.items));
        setRuns(rows(r.items));
      })
      .catch(err => {
        if (alive) setLoadError(err);
      });
    return () => { alive = false; };
  }, [active, projectId, sessionRevision, version]);

  useEffect(() => {
    if (!active || !activeRunId) {
      setDetail(undefined);
      return;
    }
    let alive = true;
    masterApi.runDetail(activeRunId, projectId)
      .then(d => { if (alive) setDetail(d); })
      .catch(err => { if (alive) setLoadError(err); });
    masterApi.candidates(activeRunId, projectId)
      .then(c => { if (alive) setCandidates(rows(c.items)); })
      .catch(() => {});
    masterApi.terms(activeRunId, projectId)
      .then(t => { if (alive) setTerms(rows(t.items)); })
      .catch(() => {});
    masterApi.evaluations(activeRunId, projectId)
      .then(ev => { if (alive) setEvaluations(rows(ev.items)); })
      .catch(() => {});
    masterApi.evidence(activeRunId, projectId)
      .then(e => { if (alive) setEvidence(rows(e.items)); })
      .catch(() => {});
    masterApi.rounds(activeRunId, projectId)
      .then(rd => { if (alive) setRounds(rows(rd.items)); })
      .catch(() => {});
    return () => { alive = false; };
  }, [active, activeRunId, projectId, sessionRevision, version]);

  function selectRun(runId: string) {
    setSelectedCandidates([]);
    setSelectedTerms([]);
    void update(() => ({ active_master_run_id: runId || null }));
  }

  function createDraft() {
    void task.run(async () => {
      const draft: LocalBudgetDraft<MasterDraftInput> = {
        project_ref: projectId,
        strategy_id: newStrategy,
        params: {},
        seed: Math.floor(Date.now() % 100000),
        track: newTrack,
        scopes: [
          {
            instrument: ctx.instrument,
            region: ctx.region,
            delay: ctx.delay,
            universe: ctx.universe,
            neutralization: ctx.neutralization,
            decay: ctx.decay,
            truncation: ctx.truncation,
            test_period: "P0Y",
            pasteurization: "ON",
            unit_handling: "VERIFY",
            nan_handling: "ON",
            max_trade: "OFF",
            visualization: false,
          },
        ],
        send_cap: unlimitedSends ? null : sendCap,
        catalog_cap: Math.max(0, catalogCap),
        max_rounds: Math.max(1, maxRounds),
      };
      const created = await studioFetch<Row>("master-regular/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(projectId && { "X-Ace-Lab-Project-Id": projectId }) },
        body: JSON.stringify({ request_id: crypto.randomUUID(), draft }),
      });
      const rid = str(created.run_id);
      setCreating(false);
      await update(() => ({
        active_master_run_id: rid,
        research_track: newTrack,
        active_strategy: newStrategy,
      }));
      refresh();
    });
  }

  const runState = str(detail?.state) || "—";
  const revision = num(detail?.revision) ?? 0;
  const strategyId = str(detail?.strategy_id) || ctx.active_strategy || "staged_batch";
  const track = (str(detail?.track) || ctx.research_track || "REGULAR") as ResearchTrack;
  const scopes = object(detail?.scopes);
  const scopeIds = Array.isArray(detail?.scopes)
    ? detail.scopes.map(s => str(object(s).id)).filter(Boolean)
    : Object.keys(scopes);
  const receipts = rows(detail?.receipts);
  const balances = object(detail?.balances);
  const sendUsed = num(detail?.send_used ?? balances.send_used) ?? 0;
  const sendMax = detail?.send_cap === null ? "Unlimited (local)" : num(detail?.send_cap ?? balances.send_cap) ?? 0;
  const catUsed = num(detail?.catalog_used ?? balances.catalog_used) ?? 0;
  const catMax = num(detail?.catalog_cap ?? balances.catalog_cap) ?? 0;
  const latestQuote = detail?.latest_quote ? object(detail.latest_quote) : undefined;
  const currentTab = TABS[section] ? section : "pool";

  return <div className="stack quant">
    <header className="stack" style={{ gap: 8 }}>
      <div>
        <small>{scopeLabel(ctx)} · Unified Orchestration</small>
        <h1>Master Regular</h1>
      </div>
      <div className="row wrap">
        <select aria-label="Active Master run" value={activeRunId} onChange={e => selectRun(e.target.value)}>
          {!runs.length && <option value="">No Master runs yet</option>}
          {runs.map(r => {
            const rid = str(r.run_id) || str(r.id);
            return <option key={rid} value={rid}>
              {rid.slice(0, 8)} · {str(r.track)} · {str(r.strategy_id)} · {str(r.state)}
            </option>;
          })}
        </select>
        <button className="primary" onClick={() => setCreating(v => !v)}>{creating ? "Cancel" : "New Run"}</button>
        <button className="quiet" onClick={() => setOverrideOpen(true)}>Manual Override</button>
        <button className="quiet" onClick={refresh}>Refresh</button>
      </div>
    </header>

    {creating && <section className="panel stack">
      <h2>Create Master Regular Draft (0 BRAIN spend)</h2>
      <small>Unlimited removes the local run cap. BRAIN quotas, batch size and concurrency still apply.</small>
      <div className="row wrap">
        <label className="row">Track
          <select value={newTrack} onChange={e => setNewTrack(e.target.value as ResearchTrack)}>
            {TRACKS.map(t => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
        <label className="row">Strategy
          <select value={newStrategy} onChange={e => setNewStrategy(e.target.value as StrategyId)}>
            {STRATEGY_IDS.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="row">Run budget (sims)
          <input type="number" min={0} step={1} disabled={unlimitedSends} value={sendCap} onChange={e => setSendCap(Math.max(0, Math.trunc(Number(e.target.value) || 0)))} style={{ width: 72 }} />
        </label>
        <label className="row">
          <input type="checkbox" checked={unlimitedSends} onChange={e => setUnlimitedSends(e.target.checked)} />
          Unlimited sends (local)
        </label>
        <label className="row">Catalog cap
          <input type="number" min={0} step={1} value={catalogCap} onChange={e => setCatalogCap(Number(e.target.value) || 0)} style={{ width: 72 }} />
        </label>
        <label className="row">Max rounds
          <input type="number" min={1} step={1} value={maxRounds} onChange={e => setMaxRounds(Number(e.target.value) || 1)} style={{ width: 64 }} />
        </label>
        <button className="primary" disabled={task.busy} onClick={createDraft}>
          {task.busy ? "Creating…" : "Create Draft"}
        </button>
      </div>
      {task.error !== undefined && <p className="warn" role="alert">{display(task.error instanceof Error ? task.error.message : task.error)}</p>}
    </section>}

    {detail && <div className="row wrap panel" style={{ padding: "8px 12px" }}>
      <Badge value={track} />
      <Badge value={runState} />
      <span className="badge">{strategyId}</span>
      <span>Rev <b>{revision}</b></span>
      <span>Run usage <b>{sendUsed} / {sendMax}</b></span>
      <span>Catalog budget <b>{catUsed} / {catMax}</b></span>
      <span>Pool <b>{candidates.length}</b></span>
      <span>Terms <b>{terms.length}</b></span>
    </div>}

    {runState === "WAITING_AUTH" && <div className="human row wrap" role="alert">
      <span className="grow">WAITING_AUTH: BRAIN session expired or changed. Renew the same account before resuming or reconciling.</span>
      <button className="primary" onClick={signIn}>Renew BRAIN Session</button>
    </div>}
    {runState === "RECONCILE_REQUIRED" && <div className="human row wrap" role="alert">
      <span className="grow">RECONCILE_REQUIRED: Uncertain delivery detected. Use GET-only reconciliation in Campaign &amp; Quote — never blind-retry.</span>
      <button onClick={() => choose("quote")}>Open Recovery</button>
    </div>}

    <SessionRequiredBanner error={loadError} retry={refresh} />
    <Sections tabs={TABS} section={currentTab} choose={choose} />

    {currentTab === "history" ? (
      <SimulateRescueView ctx={ctx} update={update} ask={ask} go={go} section="results"
        refreshJobs={refreshJobs} activeJobs={activeJobs} active={active} />
    ) : !activeRunId || !detail ? (
      <section className="panel stack">
        <h2>Get started with Master Regular</h2>
        <p>Create a draft run to unify historical sim_results, all 7 search engines, sealed exact-cache quotes, and multi-track readiness (REGULAR · POWER_POOL · ATOM).</p>
        <div className="row wrap">
          <button className="primary" onClick={() => setCreating(true)}>New Master Run</button>
          <button onClick={() => choose("history")}>Browse Legacy Sim History</button>
        </div>
      </section>
    ) : currentTab === "pool" ? (
      <CandidatePool
        runId={activeRunId}
        revision={revision}
        scopeIds={scopeIds}
        candidates={candidates}
        terms={terms}
        selectedCandidates={selectedCandidates}
        selectedTerms={selectedTerms}
        setSelectedCandidates={setSelectedCandidates}
        setSelectedTerms={setSelectedTerms}
        ctx={ctx}
        projectId={projectId}
        refresh={refresh}
        onUseAs={(cid, tid) => {
          setSelectedCandidates(old => old.includes(cid) ? old : [...old, cid]);
          if (tid) setSelectedTerms(old => old.includes(tid) ? old : [...old, tid]);
          choose(tid ? "switch" : "quote");
        }}
      />
    ) : currentTab === "quote" ? (
      <QuotePanel
        runId={activeRunId}
        revision={revision}
        state={runState}
        scopeIds={scopeIds}
        selectedCandidates={selectedCandidates}
        selectedTerms={selectedTerms}
        latestQuote={latestQuote}
        receipts={receipts}
        projectId={projectId}
        refresh={refresh}
      />
    ) : currentTab === "switch" ? (
      <StrategySwitcher
        runId={activeRunId}
        revision={revision}
        activeStrategy={strategyId}
        strategies={strategies}
        selectedTerms={selectedTerms}
        projectId={projectId}
        refresh={refresh}
      />
    ) : currentTab === "explore" ? (
      <ExplorationFeed
        runId={activeRunId}
        revision={revision}
        track={track}
        scopeIds={scopeIds}
        ctx={ctx}
        projectId={projectId}
        refresh={refresh}
      />
    ) : (
      <EvidenceLineage
        runId={activeRunId}
        evaluations={evaluations}
        evidence={evidence}
        rounds={rounds}
        candidates={candidates}
        projectId={projectId}
      />
    )}
    <ManualOverrideDrawer
      open={overrideOpen}
      onClose={() => { setOverrideOpen(false); if (section === "override") choose("pool"); }}
      ctx={ctx}
      update={update}
      ask={ask}
      activeRunId={activeRunId}
      revision={revision}
      scopeIds={scopeIds}
      projectId={projectId}
      onStaged={refresh}
    />
  </div>;
}
