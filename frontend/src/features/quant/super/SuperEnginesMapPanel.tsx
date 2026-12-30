import { Fragment, useState } from "react";
import { SUPER_STRATEGY_IDS, superApi, type SuperStrategyId } from "../../../lib/masterSuperApi";
import { num, object, rows, str, type Row } from "../../../lib/studioApi";
import { Badge, useTask } from "../shared";

const ENGINE_COPY: Record<SuperStrategyId, string> = {
  staged_grid: "Cartesian selection × combo sweep with winner inversions.",
  adaptive_tpe_map: "TPE search + 8×8 MAP-Elites across complexity descriptors.",
  selection_sweep: "Expand & gate broad selections (≥10 components).",
  combo_evolution: "Mutate generate_stats(alpha) combo weights offline.",
  source_sensitivity: "Local 0-BRAIN-spend constituent concentration audit.",
};

type Props = {
  runId: string;
  revision: number;
  activeStrategy: string;
  strategies: Row[];
  mapData?: Row;
  projectId?: string;
  onRefresh: () => void;
};

export function SuperEnginesMapPanel({
  runId,
  revision,
  activeStrategy,
  strategies,
  mapData,
  projectId,
  onRefresh,
}: Props) {
  const task = useTask();
  const [target, setTarget] = useState<SuperStrategyId>(
    (SUPER_STRATEGY_IDS.includes(activeStrategy as SuperStrategyId) ? activeStrategy : "adaptive_tpe_map") as SuperStrategyId,
  );
  const [reason, setReason] = useState("Rotate strategy at round boundary");
  const [seed, setSeed] = useState(42);
  const [notice, setNotice] = useState("");
  const [selectedCell, setSelectedCell] = useState<Row | null>(null);

  const elites = rows(mapData?.elites);
  const cellMap = new Map<string, Row>();
  for (const el of elites) {
    const cell = Array.isArray(el.cell) ? el.cell : [];
    if (cell.length === 2) cellMap.set(`${cell[0]}:${cell[1]}`, el);
  }
  const maxScore = Math.max(0.01, ...elites.map(e => Math.abs(num(e.score) ?? 0)));

  return <div className="stack" style={{ gap: 12 }}>
    {notice && <output className="panel">{notice}</output>}
    {Boolean(task.error) && <div role="alert" className="panel">{String(task.error)}</div>}

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>5 Swappable SuperAlpha Engines</h2>
        <span className="badge">{activeStrategy || "No run yet"}</span>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: 8 }}>
        {SUPER_STRATEGY_IDS.map(id => {
          const desc = strategies.find(s => str(s.strategy_id) === id);
          const isCurrent = activeStrategy === id;
          return <button key={id} className="panel stack" style={{
            textAlign: "left",
            gap: 4,
            borderColor: target === id ? "#2563eb" : isCurrent ? "#16a34a" : undefined,
          }} onClick={() => setTarget(id)}>
            <div className="row">
              <strong className="grow" style={{ fontSize: 13 }}>{id}</strong>
              {isCurrent && <Badge value="Active" />}
            </div>
            <small style={{ lineHeight: 1.35, textTransform: "none", letterSpacing: 0 }}>{str(desc?.description) || ENGINE_COPY[id]}</small>
          </button>;
        })}
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <input className="grow" value={reason} onChange={e => setReason(e.target.value)} aria-label="Switch reason" placeholder="Reason for switching strategy" />
        <input type="number" min={0} value={seed} onChange={e => setSeed(Math.max(0, Number(e.target.value) || 0))} style={{ width: 90 }} aria-label="Seed" />
        <button className="primary" disabled={task.busy || !runId || !reason.trim()} onClick={() => void task.run(async () => {
          await superApi.switchStrategy(runId, revision, target, {}, seed, reason.trim(), projectId);
          setNotice(`Switched engine to ${target}.`);
          onRefresh();
        })}>Switch Engine</button>
      </div>
    </section>

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>8×8 MAP-Elites Archive</h2>
        <small>Occupied: <strong>{num(mapData?.occupied) ?? elites.length}/64</strong> · Rows: Selection complexity (/8) · Cols: Combo ops (/10)</small>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "36px repeat(8, minmax(34px, 1fr))", gap: 4, overflowX: "auto" }}>
        <div />
        {[0, 1, 2, 3, 4, 5, 6, 7].map(c => <small key={c} style={{ textAlign: "center", opacity: 0.7 }}>C{c + 1}</small>)}
        {[0, 1, 2, 3, 4, 5, 6, 7].map(r => <Fragment key={`row-${r}`}>
          <small style={{ display: "flex", alignItems: "center", opacity: 0.7 }}>S{r + 1}</small>
          {[0, 1, 2, 3, 4, 5, 6, 7].map(c => {
            const elite = cellMap.get(`${r}:${c}`);
            const score = elite ? num(elite.score) ?? null : null;
            const alpha = score === null ? 0.08 : 0.25 + 0.75 * Math.min(1, Math.abs(score) / maxScore);
            const bg = score === null
              ? "rgba(128,128,128,0.09)"
              : score >= 0
                ? `rgba(22,163,74,${alpha.toFixed(2)})`
                : `rgba(220,38,38,${alpha.toFixed(2)})`;
            return <button key={`${r}:${c}`} title={elite ? `Score ${score?.toFixed(2)}` : "Empty"}
              onClick={() => setSelectedCell(elite ?? null)}
              style={{
                height: 36, borderRadius: 4, border: selectedCell === elite && elite ? "2px solid #fff" : "1px solid rgba(128,128,128,0.2)",
                background: bg, fontSize: 11, fontWeight: 600, padding: 0,
              }}>
              {score !== null ? score.toFixed(2) : ""}
            </button>;
          })}
        </Fragment>)}
      </div>
      {selectedCell && <div className="panel stack" style={{ gap: 4, background: "rgba(128,128,128,0.08)" }}>
        <strong>Cell Elite · Score {num(selectedCell.score)?.toFixed(3) ?? "—"}</strong>
        <pre style={{ margin: 0, whiteSpace: "pre-wrap", fontSize: 12 }}>{str(object(selectedCell.details).expression) || JSON.stringify(selectedCell.details, null, 2)}</pre>
      </div>}
    </section>
  </div>;
}
