import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, describe } from "../../lib/api";
import { effortTiers, type EffortTier, type ModelCatalogEntry, type ProviderCatalog, type ProviderInfo } from "../../lib/types";

type Catalogs = Record<string, ProviderCatalog>;
type Directory = { providers: ProviderInfo[]; catalogs: Catalogs; loading: boolean; error?: string };
let directory: Directory = { providers: [], catalogs: {}, loading: false };
const listeners = new Set<() => void>();
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
function publish(changes: Partial<Directory>) {
  directory = { ...directory, ...changes };
  listeners.forEach(listener => listener());
}

// The hub and both pickers share discovery results, including in-flight requests.
let revision = 0;
export async function loadProviders(live = false, agent?: string) {
  const request = ++revision;
  publish({ loading: true, error: undefined });
  const query = "?refresh=" + live + (agent ? "&agent_id=" + encodeURIComponent(agent) : "");
  const results = await Promise.allSettled([
    api<{ providers: ProviderInfo[] }>("/providers").then(({ providers }) => {
      if (request === revision) publish({ providers });
    }),
    api<{ providers: Catalogs }>("/providers/models" + query).then(({ providers }) => {
      if (request === revision) publish({ catalogs: agent ? { ...directory.catalogs, ...providers } : providers });
    }),
  ]);
  const failure = results.find(result => result.status === "rejected");
  if (request === revision) publish({ loading: false, error: failure && describe(failure.reason) });
}
export function useProviders() {
  const state = useSyncExternalStore(subscribe, () => directory);
  useEffect(() => { if (!revision) void loadProviders(); }, []);
  return state;
}

export type ModelSelection = { agent_id: string; model_id: string | null; effort: EffortTier | null };
type Props = {
  value?: { agent_id: string; model_id?: string | null; effort?: EffortTier | null };
  onSelect: (selection: ModelSelection) => void;
  compact?: boolean;
  disabled?: boolean;
};
const short = (tier: string) => tier === "medium" ? "med" : tier;

function friendlyProvider(id: string, label?: string) {
  if (id === "codex-acp") return "Codex";
  if (id === "antigravity-acp") return "Antigravity";
  if (id === "mock-acp") return "Mock";
  return label || id;
}

export function ModelPicker({ value, onSelect, compact, disabled }: Props) {
  const { providers, catalogs, loading, error } = useProviders();
  const [open, setOpen] = useState(false);
  const [agent, setAgent] = useState("");
  const [query, setQuery] = useState("");
  const trigger = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const current = providers.find(p => p.id === value?.agent_id);
  const entry = value && catalogs[value.agent_id]?.models.find(m => m.id === value.model_id);
  const selected = providers.find(p => p.id === agent) ?? current ?? providers[0];
  const catalog = selected && catalogs[selected.id];
  const family = !value?.model_id || value.model_id === "default" ? "Default" : entry?.family || value.model_id;
  const selection = value ? friendlyProvider(value.agent_id, current?.label) + " · " + family : "Use task route";
  const groups = new Map<string, ModelCatalogEntry[]>();
  if (open) for (const model of catalog?.models ?? []) {
    if (![model.name, model.id, model.family, model.effort].join(" ").toLowerCase().includes(query.trim().toLowerCase())) continue;
    const group = groups.get(model.family) ?? [];
    group.push(model);
    groups.set(model.family, group);
  }

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }
  useLayoutEffect(() => {
    if (!open || disabled) return;
    const panel = popup.current!;
    const button = trigger.current!;
    function position() {
      const rect = button.getBoundingClientRect();
      const rail = button.closest(".rail")?.getBoundingClientRect() ?? rect;
      const above = rect.top > window.innerHeight - rect.bottom;
      const space = above ? rect.top : window.innerHeight - rect.bottom;
      Object.assign(panel.style, {
        left: rail.left + 8 + "px", width: rail.width - 16 + "px",
        maxHeight: Math.min(440, space - 16) + "px",
        bottom: above ? window.innerHeight - rect.top + 6 + "px" : "auto",
        top: above ? "auto" : rect.bottom + 6 + "px",
      });
    }
    function outside(e: Event) {
      if (!panel.contains(e.target as Node) && !button.contains(e.target as Node)) setOpen(false);
    }
    position();
    panel.querySelector("input")?.focus();
    window.addEventListener("resize", position);
    document.addEventListener("scroll", position, true);
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      window.removeEventListener("resize", position);
      document.removeEventListener("scroll", position, true);
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open, disabled]);
  useEffect(() => { if (disabled) setOpen(false); }, [disabled]);

  function choose(model?: ModelCatalogEntry) {
    if (!selected || disabled) return;
    const effort = effortTiers.find(tier => tier === model?.effort) ?? null;
    onSelect({ agent_id: selected.id, model_id: model?.id ?? null, effort });
    close();
  }
  const title = disabled ? "Model changes are disabled while the thread is busy"
    : [selection, value?.effort].filter(Boolean).join(" · ");
  return <div className={"model-picker" + (compact ? " compact" : "")} title={title}
    onKeyDown={e => {
      if (open && e.key === "Escape") { e.preventDefault(); close(); }
    }}>
    <button ref={trigger} type="button" className="model-trigger row" aria-haspopup="dialog" aria-expanded={open}
      aria-label={"Choose model · " + title} disabled={disabled} onClick={() => {
        setQuery(""); setAgent(value?.agent_id ?? ""); setOpen(!open);
      }}>
      <i className={current?.available ? "dot" : "dot amber"} />
      <b>{selection}</b>
      {value?.effort && <span className="effort">{short(value.effort)}</span>}<span aria-hidden>⌄</span>
    </button>
    {open && !disabled && <div ref={popup} className="model-popup" role="dialog" aria-label="Choose a model" title="">
      <div className="row">
        <input className="grow" type="search" value={query} placeholder="Search models" aria-label="Search models"
          onChange={e => setQuery(e.target.value)} onKeyDown={e => { if (e.key === "Enter") e.preventDefault(); }} />
        <button type="button" disabled={loading} onClick={() => loadProviders(true)}>{loading ? "Loading…" : "Refresh Live Models"}</button>
      </div>
      <div className="provider-options row wrap">
        {providers.map(p => <button key={p.id} type="button" aria-pressed={p.id === selected?.id}
          title={p.label + " · " + (p.reason ?? "Available")} onClick={() => setAgent(p.id)}>
          <i className={p.available ? "dot" : "dot amber"} />{p.id} · {catalogs[p.id]?.models.length ?? 0}
        </button>)}
      </div>
      <div role="alert">{error || catalog?.error}</div>
      {selected && <button type="button" className="provider-default" onClick={() => choose()}>
        Provider default{selected.default_model && " · " + selected.default_model}
      </button>}
      {!groups.size && !loading && <p>{query ? "No matching models." : "No models discovered."}</p>}
      {[...groups].map(([name, models]) => <div className="model-family" key={name}>
        {models.some(m => m.effort) && <b>{name}</b>}
        <div className="row wrap">{models.map(m => <button key={m.id} type="button"
          title={[m.name, m.id, m.description].filter(Boolean).join(" · ")}
          aria-label={m.id} aria-pressed={value?.agent_id === selected.id && value.model_id === m.id}
          onClick={() => choose(m)}>{m.effort ? short(m.effort) : m.name}</button>)}</div>
      </div>)}
    </div>}
  </div>;
}
