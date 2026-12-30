import { useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { SessionContext, SessionRequiredBanner } from "../../components/SessionRequiredBanner";
import { isRow, num, object, str, StudioError, studioFetch, type Row } from "../../lib/studioApi";
import type { UpdateContext } from "../../lib/useStudioContext";
import type { QuantRoute, StudioContext } from "../../lib/types";

export type QuantProps = {
  ctx: StudioContext; update: UpdateContext; ask: (prompt: string) => void;
  go: (route: QuantRoute, section?: string) => void;
};
export type SectionProps = { section?: string; choose: (section: string) => void };
export function Sections({ tabs, section, choose }: SectionProps & { tabs: Record<string, string> }) {
  return <div className="hub-tabs row wrap" role="group" aria-label="View sections">
    {Object.entries(tabs).map(([id, label]) => <button key={id} aria-pressed={(section || Object.keys(tabs)[0]) === id}
      onClick={() => choose(id)}>{label}</button>)}
  </div>;
}

export function useStudio(path: string, interval = 0) {
  const { revision } = useContext(SessionContext);
  const [result, setResult] = useState<{ path: string; revision: number; data?: unknown; error?: unknown; at?: Date }>();
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion(v => v + 1), []);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function load() {
      try {
        const data = await studioFetch(path, { signal }).catch(error => {
          // Current Katyusha mounts /evolution. Also accept the Spec 037 /evolve alias.
          if (path === "evolution/runs" && error instanceof StudioError && error.status === 404)
            return studioFetch("evolve/runs", { signal });
          throw error;
        });
        if (!signal.aborted) setResult({ path, revision, data, at: new Date() });
      } catch (error) {
        const denied = error instanceof StudioError && [401, 403].includes(error.status);
        if (!signal.aborted) setResult(previous => ({
          ...(!denied && previous?.path === path && previous.revision === revision && previous), path, revision, error,
        }));
      }
      if (!signal.aborted && interval) timer = window.setTimeout(load, interval);
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, revision, version, interval]);
  const current = result?.path === path && result.revision === revision ? result : undefined;
  return { ...current, refresh, loading: !!path && !current };
}

export function useTask() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function run(task: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(undefined);
    try { await task(); }
    catch (e) { setError(e); }
    finally { setBusy(false); }
  }
  return { busy, run, error };
}
export function Feedback({ resource }: { resource: ReturnType<typeof useStudio> }) {
  return resource.loading ? <p role="status">Loading…</p>
    : <SessionRequiredBanner error={resource.error} retry={resource.refresh} />;
}
export function Card({ title, children, resource }: {
  title: string; children: ReactNode; resource?: ReturnType<typeof useStudio>;
}) {
  return <section className="panel stack">
    <div className="row"><h2 className="grow">{title}</h2>
      {resource && <button className="quiet" onClick={resource.refresh} aria-label={"Refresh " + title}>Refresh</button>}
    </div>
    {resource && <Feedback resource={resource} />}
    {(!resource || resource.data !== undefined) && children}
  </section>;
}
export function display(value: unknown): string {
  if (num(value) !== undefined) return String(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map(display).join(", ") || "—";
  return str(value).trim() || "—";
}
export function metric(value: unknown, percent = false) {
  const n = num(value);
  return n == null ? "—" : n.toLocaleString("en-US", {
    maximumFractionDigits: percent ? 2 : 5, style: percent ? "percent" : "decimal",
  });
}
export function Badge({ value }: { value: unknown }) {
  const text = display(value);
  const color = /^(pass(ed)?|valid|running|done|active|eligible|covered|selected)$/i.test(text) ? "pass"
    : /^(error|fail(ed)?|invalid|reject(ed)?|blocked|vetoed)$/i.test(text) ? "fail" : "warn";
  return <span className={"badge " + color}>{text}</span>;
}
export type Columns = Record<string, string>;
export function Table({ data, columns, empty = "No records yet.", actions }: {
  data: Row[]; columns: Columns; empty?: string; actions?: (row: Row) => ReactNode;
}) {
  if (!data.length) return <p>{empty}</p>;
  const keys = Object.keys(columns);
  const value = (row: Row, key: string) => key.split(".").reduce<unknown>((v, k) => object(v)[k], row);
  const numeric = keys.filter(k => data.some(r => num(value(r, k)) !== undefined || /^-?\d+(\.\d+)?$/.test(str(value(r, k)))));
  const align = (key: string) => numeric.includes(key) ? "numeric" : "";
  return <div className="scroll ledger"><table><thead><tr>
    {keys.map(k => <th className={align(k)} key={k}>{columns[k]}</th>)}
    {actions && <th>Actions</th>}
  </tr></thead><tbody>{data.map((r, i) => <tr key={i}>
    {keys.map(k => <td key={k} className={align(k)}>
      {["status", "state", "signal"].includes(k) ? <Badge value={value(r, k)} /> : display(value(r, k))}
    </td>)}
    {actions && <td>{actions(r)}</td>}
  </tr>)}</tbody></table></div>;
}
export function Properties({ data }: { data: unknown }) {
  const entries = Object.entries(object(data));
  if (!entries.length) return <p>No details available.</p>;
  return <dl className="properties">{entries.map(([key, value]) =>
    <div key={key}><dt>{key.replaceAll("_", " ")}</dt>
      <dd>{isRow(value) || (Array.isArray(value) && value.some(isRow))
        ? <details><summary>Inspect</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
        : display(value)}</dd></div>)}</dl>;
}
