import { useContext, useEffect, useState } from "react";
import { scopeLabel, studioFetch } from "../lib/studioApi";
import type { AccountScopeOption, DataOptionsResponse, StudioContext } from "../lib/types";
import type { UpdateContext } from "../lib/useStudioContext";
import { SessionContext } from "./SessionRequiredBanner";

const unique = <T,>(values: T[]) => [...new Set(values)];
const instrumentOf = (record: AccountScopeOption) => record.instrument || "EQUITY";

function AccountFields({ ctx, records }: { ctx: StudioContext; records: AccountScopeOption[] }) {
  const [draft, setDraft] = useState<Pick<StudioContext, "instrument" | "region" | "delay" | "universe" | "neutralization">>(ctx);
  const instruments = unique(records.map(instrumentOf)).sort();
  const instrument = instruments.includes(draft.instrument) ? draft.instrument : instruments[0];
  const account = records.filter(r => instrumentOf(r) === instrument);
  const regions = unique([...account.map(r => r.region), ctx.region]).sort();
  const region = regions.includes(draft.region) ? draft.region : regions[0];
  const regional = account.filter(r => r.region === region);
  // Keep a saved region outside the account matrix editable without borrowing another region's settings.
  const delays = regional.length ? unique(regional.map(r => r.delay)).sort((a, b) => a - b) : [ctx.delay];
  const delay = delays.includes(draft.delay) ? draft.delay : delays[0];
  const matches = regional.filter(r => r.delay === delay);
  const universes = matches.length ? unique(matches.flatMap(r => r.universes)) : [ctx.universe];
  const neutralizations = matches.length ? unique(matches.flatMap(r => r.neutralizations)) : [ctx.neutralization];
  const universe = universes.includes(draft.universe) ? draft.universe : universes[0];
  const neutralization = [draft.neutralization, "SUBINDUSTRY", "INDUSTRY"].find(n => neutralizations.includes(n))
    ?? neutralizations[0];
  const current = { instrument, region, delay, universe, neutralization };
  function changeInstrument(next: string) {
    const available = records.filter(r => instrumentOf(r) === next).map(r => r.region).sort();
    setDraft({ ...current, instrument: next, region: available.includes(region) ? region : available[0] });
  }
  return <>
    {instruments.length > 1 ? <label>Instrument<select name="instrument" value={instrument}
      onChange={e => changeInstrument(e.target.value)}>
      {instruments.map(i => <option key={i}>{i}</option>)}
    </select></label> : <input type="hidden" name="instrument" value={instrument} />}
    <label>Region<select name="region" value={region} onChange={e => setDraft({ ...current, region: e.target.value })}>
      {regions.map(r => <option key={r}>{r}</option>)}
    </select></label>
    <label>Delay<select name="delay" value={delay} onChange={e => setDraft({ ...current, delay: Number(e.target.value) })}>
      {delays.map(d => <option key={d}>{d}</option>)}
    </select></label>
    <label>Universe<select required name="universe" value={universe ?? ""}
      onChange={e => setDraft({ ...current, universe: e.target.value })}>
      {universes.map(u => <option key={u}>{u}</option>)}
    </select></label>
    <label>Neutralization<select required name="neutralization" value={neutralization ?? ""}
      onChange={e => setDraft({ ...current, neutralization: e.target.value })}>
      {neutralizations.map(n => <option key={n}>{n}</option>)}
    </select></label>
  </>;
}

export function ScopeBar({ ctx, update, open, toggle }: {
  ctx?: StudioContext; update: UpdateContext; open: boolean; toggle: (open: boolean) => void;
}) {
  const { revision: sessionRevision } = useContext(SessionContext);
  const label = ctx ? scopeLabel(ctx) : "Scope —";
  return <>
    <button className="pill scope" disabled={!ctx} title={label} aria-expanded={open}
      onClick={() => toggle(true)}>{label}</button>
    {open && ctx && <ScopeDialog key={sessionRevision} ctx={ctx} update={update} toggle={toggle} />}
  </>;
}

function ScopeDialog({ ctx, update, toggle }: {
  ctx: StudioContext; update: UpdateContext; toggle: (open: boolean) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState(false);
  const [records, setRecords] = useState<AccountScopeOption[]>([]);
  const [sync, setSync] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    setError("");
    studioFetch<DataOptionsResponse>(sync ? "data/options?refresh=true" : "data/options", { signal }).then(data => {
      if (signal.aborted) return;
      setRecords(data.records ?? []);
      if (sync && !data.records?.length) setError("No account scopes returned. Check your BRAIN session.");
    }).catch(() => {
      if (!signal.aborted) setError(sync ? "Sync failed. Check your BRAIN session and connection." : "Account options unavailable.");
    }).finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [sync]);

  return <dialog className="scope-pop" aria-label="Research scope" onClose={() => toggle(false)}
      ref={el => { if (el && !el.open) el.showModal(); }} onClick={e => { if (e.target === e.currentTarget) toggle(false); }}>
      <form className="stack" onSubmit={async e => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const read = (key: string) => String(data.get(key)).trim().toUpperCase();
        setSaving(true);
        setFailure(false);
        const ok = await update(() => ({ instrument: read("instrument"), region: read("region"), universe: read("universe"),
          neutralization: read("neutralization"), delay: Number(read("delay")), decay: Number(read("decay")),
          truncation: Number(read("truncation")) }));
        setSaving(false);
        setFailure(!ok);
        if (ok) toggle(false);
      }}>
        <div className="row wrap scope-header">
          <h2 className="grow">Project scope</h2>
          <span role="status">{loading ? (sync ? "Syncing…" : "Loading…")
            : records.length ? `Account · ${records.length} scopes` : "Manual fallback"}</span>
          <button type="button" disabled={loading || saving} onClick={() => setSync(n => n + 1)}>Sync from BRAIN</button>
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="provider-fields">
          {records.length ? <AccountFields ctx={ctx} records={records} /> : <>
            <input type="hidden" name="instrument" value={ctx.instrument || "EQUITY"} />
            <label>Region<input required pattern="[A-Za-z0-9_]{1,16}" name="region" defaultValue={ctx.region} /></label>
            <label>Delay<input required type="number" min={0} max={5} name="delay" defaultValue={ctx.delay} /></label>
            <label>Universe<input required maxLength={32} name="universe" defaultValue={ctx.universe} /></label>
            <label>Neutralization<input required maxLength={48} name="neutralization" defaultValue={ctx.neutralization} /></label>
          </>}
          <label>Decay<input required type="number" min={0} max={120} name="decay" defaultValue={ctx.decay} /></label>
          <label>Truncation<input required type="number" step="any" min={0} max={1} name="truncation" defaultValue={ctx.truncation} /></label>
        </div>
        <p>Changes apply to this project and its agents.</p>
        {failure && <p role="alert">Could not save scope. Check your settings and connection.</p>}
        <div className="row"><button type="button" onClick={() => toggle(false)}>Cancel</button>
          <button className="primary grow" disabled={saving || loading}>Apply scope</button></div>
      </form>
    </dialog>;
}
