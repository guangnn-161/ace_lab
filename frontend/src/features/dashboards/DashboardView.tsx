import { useEffect, useState } from "react";
import { post, useAction, useResource } from "../../lib/api";
import type { Block, Dashboard, Watch, WatchRun } from "../../lib/types";

type Props = {
  pid: string; slug: string | null; choose: (slug: string | null) => void;
  open: (url: string) => void; revision: number;
};

// Watch cards are arbitrary JSON. Keep conversion failures local to the card.
function card(block: Block, pid: string, open: Props["open"]) {
  try {
    return <>
      <h2>{String(block.title ?? block.id ?? block.kind ?? "Block")}</h2>
      {renderBlock(block, pid, open)}
    </>;
  } catch {
    return <p role="alert">Unable to display this block. Check the watch output.</p>;
  }
}

function renderBlock(block: Block, pid: string, open: Props["open"]) {
  if (block.error) return <p role="alert">{block.error}</p>;
  const data = block.data;
  switch (block.kind) {
    case "note": return <pre>{String(data ?? "")}</pre>;
    case "suggest": return <p className="suggest">{String(block.hint ?? block.title ?? "")}</p>;
    case "embed":
      if (typeof block.path !== "string") break;
      const path = block.path.replaceAll("\\", "/").split("/").map(encodeURIComponent).join("/");
      return <button onClick={() => open(`acefile://${pid}/${path}`)}>Open report ↗</button>;
    case "figure":
      if (data && typeof data === "object" && "value" in data)
        return <div className="figure">{String(data.value ?? "—")} <small>{"unit" in data && String(data.unit ?? "")}</small>
          <p>{"label" in data && String(data.label)}</p></div>;
      if (typeof data === "number" || typeof data === "string") return <div className="figure">{data}</div>;
      break;
    case "bars":
      if (!Array.isArray(data) || !data.every(row => row && Number.isFinite(row.value))) break;
      const max = data.reduce((m, row) => Math.max(m, Math.abs(row.value)), 0) || 1;
      return data.map((row, i) => <div className="row bar" key={i}>
        <span>{String(row.label)}</span><div className="grow">
          <i className={row.value < 0 ? "negative" : ""} style={{ width: Math.abs(row.value) / max * 100 + "%" }} />
        </div><code>{row.value}</code>
      </div>);
    case "table":
      if (!data || typeof data !== "object" || !("columns" in data && "rows" in data)) break;
      const { columns, rows } = data;
      if (!Array.isArray(columns) || !Array.isArray(rows) || !rows.every(Array.isArray)) break;
      const numeric = columns.map((_, i) => rows.some((row: unknown[]) => typeof row[i] === "number"));
      return <div className="scroll"><table><thead><tr>
        {columns.map((c, i) => <th key={i} className={numeric[i] ? "numeric" : ""}>{String(c ?? "—")}</th>)}
      </tr></thead><tbody>{rows.map((row, i) => <tr key={i}>
        {columns.map((_, j) => <td key={j} className={numeric[j] ? "numeric" : ""}>{String(row[j] ?? "—")}</td>)}
      </tr>)}</tbody></table></div>;
  }
  return <p role="alert">Invalid block data. Check the watch output.</p>;
}

export function DashboardView({ pid, slug, choose, open, revision }: Props) {
  const base = "/projects/" + pid;
  const watches = useResource<Watch[]>(base + "/watches", revision);
  const dashboards = useResource<Dashboard[]>(base + "/dashboards", revision);
  const current = dashboards.data?.find(d => d.slug === slug) ?? dashboards.data?.[0];
  const { busy, run, error } = useAction();
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (dashboards.data && current?.slug !== slug) choose(current?.slug ?? null);
  }, [dashboards.data, current, slug, choose]);

  function execute(id?: string) {
    void run(async () => {
      if (id) {
        const result = await post<WatchRun>(base + "/watches/" + id + "/run");
        setNotice(`${id} · ${result.status} ${result.error_message ?? ""}`);
      } else {
        const tick = await post<{ checked: number; executed: string[]; skipped: string[] }>(base + "/watches/tick");
        setNotice(`${tick.checked} checked · ${tick.executed.length} executed · ${tick.skipped.length} skipped`);
      }
      watches.refresh();
      dashboards.refresh();
    });
  }

  return <div className="stack">
    <header className="row wrap"><h1 className="grow">Dashboards</h1>
      {current && <select aria-label="Dashboard" value={current.slug} onChange={e => choose(e.target.value)}>
        {dashboards.data?.map(d => <option key={d.slug} value={d.slug}>{String(d.title ?? d.slug)}</option>)}
      </select>}
    </header>
    <div role="alert">{error || dashboards.error || watches.error || current?.error}</div>
    {current ? <>
      {current.description && <p>{String(current.description)}</p>}
      <div className="dashboard">{current.blocks.map((block, index) => <section key={index} className="panel"
        style={{ gridColumn: "span " + (block.width ?? 12) }}>
        {card(block, pid, open)}
      </section>)}</div>
    </> : <p>Dashboard definitions appear here from config/dashboards.</p>}
    <section className="panel">
      <div className="row"><h2 className="grow">Watches</h2>
        <button disabled={busy} onClick={() => execute()}>Tick Schedule</button></div>
      {notice && <output>{notice}</output>}
      {watches.data?.map(w => <div className="row line wrap" key={w.id}>
        <div className="grow"><b>{w.title}</b><p>{w.paused ? "Paused" : w.schedule} · {w.latest_state?.status ?? "Never run"}</p>
          <div role="alert">{w.latest_state?.error_message}</div></div>
        <button disabled={busy} onClick={() => execute(w.id)}>Run Watch</button>
      </div>)}
      {!watches.data?.length && <p>No watches configured for this project.</p>}
    </section>
  </div>;
}
