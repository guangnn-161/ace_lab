import { object, type Row } from "../../../lib/studioApi";
import { Badge, Table } from "../shared";

type Props = {
  evidence: Row[];
  rounds: Row[];
};

export function SuperEvidencePanel({ evidence, rounds }: Props) {
  return <div className="stack" style={{ gap: 12 }}>
    <div className="human" role="note">
      HUMAN-ONLY SUPERALPHA SUBMISSION · ZERO AGENT AUTO-SUBMIT — Agents validate, pair, search, and audit local constituent concentration only. Final SuperAlpha submission must be executed manually by the researcher on WorldQuant BRAIN.
    </div>
    <section className="panel stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Readiness Evidence Pack ({evidence.length})</h2>
      <Table data={evidence.map(e => {
        const m = object(e.metrics);
        return {
          ...e,
          status_badge: <Badge value={String(e.status ?? "—")} />,
          sharpe: m.sharpe ?? null,
          fitness: m.fitness ?? null,
          turnover: m.turnover ?? null,
        };
      })}
        columns={{ alpha_id: "Alpha", status_badge: "Status", sharpe: "Sharpe", fitness: "Fitness", turnover: "Turnover", pair_id: "Pair" }}
        empty="No passing or verified SuperAlpha evidence yet." />
    </section>
    <section className="panel stack" style={{ gap: 8 }}>
      <h2 style={{ margin: 0 }}>Immutable Rounds &amp; Strategy Transitions ({rounds.length})</h2>
      <Table data={rounds}
        columns={{ round_no: "Round", event: "Event", state: "State", revision: "Rev", actor: "Actor", request_id: "Request" }}
        empty="No rounds or transitions recorded yet." />
    </section>
  </div>;
}
