import { useState } from "react";
import { masterApi, type StrategyId } from "../../../lib/masterRegularApi";
import { str, type Row } from "../../../lib/studioApi";
import { Badge, display, useTask } from "../shared";

const LABELS: Record<string, string> = {
  staged_batch: "Staged Batch",
  evolution: "Evolution + Path Relink",
  memetic: "Memetic Pool",
  forge: "Alpha Forge",
  closed_loop: "Closed Loop",
  rescue_tuner: "Rescue Tuner",
  transfer: "Cross-Region Transfer",
};

export function StrategySwitcher({
  runId,
  revision,
  activeStrategy,
  strategies,
  selectedTerms,
  projectId,
  refresh,
}: {
  runId: string;
  revision: number;
  activeStrategy: string;
  strategies: Row[];
  selectedTerms: string[];
  projectId?: string;
  refresh: () => void;
}) {
  const task = useTask();
  const [target, setTarget] = useState<StrategyId>(
    (strategies.find(s => str(s.strategy_id) !== activeStrategy)?.strategy_id as StrategyId) || "evolution",
  );
  const [seed, setSeed] = useState(42);
  const [reason, setReason] = useState("Explore compatible candidates with next engine");
  const [result, setResult] = useState<Row>();

  function doSwitch() {
    void task.run(async () => {
      const res = await masterApi.switchStrategy(
        runId,
        revision,
        target,
        {},
        seed,
        selectedTerms,
        reason.trim() || "Strategy switch",
        projectId,
      );
      setResult(res);
      refresh();
    });
  }

  return <div className="stack">
    <section className="panel stack">
      <h2>7 Pluggable Search Engines</h2>
      <div className="row wrap">
        {strategies.map(s => {
          const sid = str(s.strategy_id) as StrategyId;
          const isActive = sid === activeStrategy;
          const isTarget = sid === target;
          return <button
            key={sid}
            className={isTarget ? "primary" : isActive ? "pass" : ""}
            aria-pressed={isTarget}
            disabled={isActive}
            onClick={() => setTarget(sid)}
            style={{ minWidth: 168, textAlign: "left", padding: "10px 12px" }}
          >
            <div className="row">
              <b className="grow">{LABELS[sid] ?? sid}</b>
              {isActive && <Badge value="ACTIVE" />}
            </div>
            <small>{display(s.capabilities)}</small>
          </button>;
        })}
      </div>
    </section>

    <section className="panel stack">
      <h2>Transactional Mid-Run Hot-Swap</h2>
      <p>
        Active: <b>{LABELS[activeStrategy] ?? activeStrategy}</b> → Target: <b>{LABELS[target] ?? target}</b> ·{" "}
        Carrying <b>{selectedTerms.length}</b> selected term(s). Cumulative budget and lineage remain intact.
      </p>
      <div className="row wrap">
        <label className="row">Seed
          <input
            type="number"
            min={0}
            value={seed}
            onChange={e => setSeed(Math.max(0, Number(e.target.value) || 0))}
            style={{ width: 92 }}
          />
        </label>
        <input
          className="grow"
          type="text"
          aria-label="Switch reason"
          placeholder="Reason for strategy switch"
          value={reason}
          onChange={e => setReason(e.target.value)}
        />
        <button
          className="primary"
          disabled={task.busy || target === activeStrategy || !reason.trim()}
          onClick={doSwitch}
        >
          {task.busy ? "Switching…" : `Switch to ${LABELS[target] ?? target}`}
        </button>
      </div>
      {task.error !== undefined && <p className="warn" role="alert">{String(task.error instanceof Error ? task.error.message : task.error)}</p>}
      {result && <output>
        Switched: state={display(result.state)} · strategy={display(result.strategy_id ?? result.pending_strategy_id)} ·{" "}
        config_version={display(result.config_version)} · rev={display(result.revision)}
      </output>}
    </section>
  </div>;
}
