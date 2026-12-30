import { useState } from "react";
import { superApi } from "../../../lib/masterSuperApi";
import { object, rows, str, type Row } from "../../../lib/studioApi";
import { Badge, display, Table, useTask } from "../shared";

type Props = {
  runId: string;
  revision: number;
  detail?: Row;
  components: Row[];
  pairs: Row[];
  evaluations: Row[];
  projectId?: string;
  onRefresh: () => void;
  selectedPairs: string[];
  setSelectedPairs: (ids: string[]) => void;
};

export function SuperStudioPanel({
  runId,
  revision,
  detail,
  components,
  pairs,
  evaluations,
  projectId,
  onRefresh,
  selectedPairs,
  setSelectedPairs,
}: Props) {
  const task = useTask();
  const [selText, setSelText] = useState('own && turnover < 0.7 && long_count > 100');
  const [comboText, setComboText] = useState('1\ns = generate_stats(alpha); rank(ts_mean(s.returns, 250))');
  const [ownOnly, setOwnOnly] = useState(true);
  const [autoPair, setAutoPair] = useState(true);
  const [template, setTemplate] = useState('own && category == "{cat}" && turnover < {to}');
  const [varsJson, setVarsJson] = useState('{"cat":["FUNDAMENTAL","ANALYST","PRICE_MOMENTUM"],"to":["0.5","0.7"]}');
  const [validation, setValidation] = useState<Row | null>(null);
  const [notice, setNotice] = useState("");
  const scopes = Object.keys(object(detail?.scopes));

  const lines = (raw: string) => raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);

  function togglePair(id: string) {
    setSelectedPairs(selectedPairs.includes(id) ? selectedPairs.filter(x => x !== id) : [...selectedPairs, id]);
  }

  return <div className="stack" style={{ gap: 12 }}>
    {notice && <output className="panel">{notice}</output>}
    {Boolean(task.error) && <div role="alert" className="panel">{String(task.error)}</div>}

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>Stage Selections &amp; Combos (0 BRAIN Spend)</h2>
        <label className="row" style={{ gap: 4 }}><input type="checkbox" checked={ownOnly} onChange={e => setOwnOnly(e.target.checked)} /> own &amp;&amp; only</label>
        <label className="row" style={{ gap: 4 }}><input type="checkbox" checked={autoPair} onChange={e => setAutoPair(e.target.checked)} /> Auto-pair</label>
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 10 }}>
        <label className="stack" style={{ gap: 4 }}>
          <small>Selections (one per line · alpha attributes only)</small>
          <textarea rows={4} value={selText} onChange={e => setSelText(e.target.value)} />
        </label>
        <label className="stack" style={{ gap: 4 }}>
          <small>Combos (one per line · 1, combo_a, or s = generate_stats(alpha); ...)</small>
          <textarea rows={4} value={comboText} onChange={e => setComboText(e.target.value)} />
        </label>
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <button disabled={task.busy} onClick={() => void task.run(async () => {
          setNotice("");
          const res = await superApi.validate(lines(selText), lines(comboText), ownOnly, projectId);
          setValidation(res);
          setNotice("Offline validation complete (0 BRAIN calls).");
        })}>Validate Offline</button>
        <button className="primary" disabled={task.busy || !runId || scopes.length === 0} onClick={() => void task.run(async () => {
          setNotice("");
          const res = await superApi.stage(runId, revision, scopes, lines(selText), lines(comboText), ownOnly, autoPair, projectId);
          const sc = Array.isArray(res.selection_ids) ? res.selection_ids.length : 0;
          const cc = Array.isArray(res.combo_ids) ? res.combo_ids.length : 0;
          const pc = Array.isArray(res.pair_ids) ? res.pair_ids.length : 0;
          setNotice(`Staged ${sc} selection(s), ${cc} combo(s), ${pc} pair(s).`);
          onRefresh();
        })}>Stage &amp; Pair into Run</button>
        <button disabled={task.busy || !runId} onClick={() => void task.run(async () => {
          setNotice("");
          const res = await superApi.importHistory(runId, revision, false, 200, projectId);
          setNotice(`Imported ${display(res.accepted ?? 0)} historical SuperAlpha record(s) (${display(res.duplicates ?? 0)} skipped).`);
          onRefresh();
        })}>Import History (Cache Reuse)</button>
      </div>
      {validation && <div className="row wrap" style={{ gap: 12, fontSize: 12 }}>
        <span>Selections OK: <strong>{rows(validation.selection).filter(r => r.ok === true).length}/{rows(validation.selection).length}</strong></span>
        <span>Combos OK: <strong>{rows(validation.combo).filter(r => r.ok === true).length}/{rows(validation.combo).length}</strong></span>
      </div>}
    </section>

    <section className="panel stack" style={{ gap: 8 }}>
      <h3 style={{ margin: 0 }}>Selection Template Expander</h3>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 8 }}>
        <input value={template} onChange={e => setTemplate(e.target.value)} aria-label="Selection template" />
        <input value={varsJson} onChange={e => setVarsJson(e.target.value)} aria-label="Template variables JSON" />
      </div>
      <div>
        <button disabled={task.busy} onClick={() => void task.run(async () => {
          const parsed = JSON.parse(varsJson) as Record<string, string[]>;
          const res = await superApi.expandTemplates([template], parsed, [], 50, projectId);
          const list = Array.isArray(res.expressions) ? res.expressions.map(String) : [];
          if (list.length) setSelText(list.join("\n"));
          setNotice(`Expanded ${list.length} selection expression(s) into editor.`);
        })}>Expand into Selections</button>
      </div>
    </section>

    <section style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: 12 }}>
      <section className="panel stack" style={{ gap: 8 }}>
        <h3 style={{ margin: 0 }}>Staged Components ({components.length})</h3>
        <Table data={components.map(c => ({
          ...c,
          usable_lbl: c.usable === 1 || c.usable === true ? "Usable (>=10)" : c.usable === 0 || c.usable === false ? "<10" : "—",
        }))}
          columns={{ kind: "Kind", status: "Status", component_count: "Count", usable_lbl: "Gate", expression: "Expression" }}
          empty="No components staged yet." />
      </section>
      <section className="panel stack" style={{ gap: 8 }}>
        <div className="row wrap">
          <h3 className="grow" style={{ margin: 0 }}>Staged Pairs ({pairs.length})</h3>
          {pairs.length > 0 && <button className="quiet" onClick={() => setSelectedPairs(
            selectedPairs.length === pairs.length ? [] : pairs.map(p => str(p.id || p.pair_id))
          )}>{selectedPairs.length === pairs.length ? "Clear" : "Select All"}</button>}
        </div>
        <Table data={pairs} columns={{ id: "Pair", state: "State", selection_id: "Selection", combo_id: "Combo" }}
          empty="Stage selections and combos with Auto-pair enabled."
          actions={p => {
            const pid = str(p.id || p.pair_id);
            return <input type="checkbox" aria-label={"Select pair " + pid} checked={selectedPairs.includes(pid)} onChange={() => togglePair(pid)} />;
          }} />
      </section>
    </section>

    <section className="panel stack" style={{ gap: 8 }}>
      <h3 style={{ margin: 0 }}>Pair Evaluations ({evaluations.length})</h3>
      <Table data={evaluations.map(e => {
        const m = object(e.metrics);
        return {
          ...e,
          status_badge: <Badge value={str(e.status)} />,
          sharpe: m.sharpe ?? null,
          fitness: m.fitness ?? null,
          turnover: m.turnover ?? null,
        };
      })}
        columns={{ alpha_id: "Alpha", status_badge: "Status", sharpe: "Sharpe", fitness: "Fitness", turnover: "Turnover", pair_id: "Pair" }}
        empty="No evaluations yet. Import historical SuperAlphas or approve a round." />
    </section>
  </div>;
}
