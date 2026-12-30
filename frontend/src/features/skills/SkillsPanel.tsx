import { useEffect, useId, useState } from "react";
import { api, del, describe, post, RequestError, useAction, useResource } from "../../lib/api";
import { loadProviders, useProviders } from "../threads/ModelPicker";
import { effortTiers, skillCategories, type ProviderInfo, type Routing, type ProjectSkills, type Skill, type SkillCategory, type SkillComponent,
  type SkillDetail, type SkillSyncResult, type Status } from "../../lib/types";

function Inspector({ id }: { id: string }) {
  const base = "/skills/" + encodeURIComponent(id);
  const detail = useResource<SkillDetail>(base);
  const uid = useId();
  const [tab, setTab] = useState(0);
  const skill = detail.data;
  const reference = skill?.references[tab - 2];
  const component = useResource<SkillComponent>(reference
    ? base + "/component?path=" + encodeURIComponent(reference.path) : "");

  if (detail.error) return <div role="alert">{detail.error} <button onClick={detail.refresh}>Retry</button></div>;
  if (!skill) return <p role="status">Loading skill…</p>;
  const tabs = ["SKILL.md", skill.playbook_path, ...skill.references.map(ref => ref.title)];
  const text = tab === 0 ? skill.skill_md : tab === 1 ? skill.playbook_md : component.data?.content;
  return <section className="skill-inspector stack" aria-label={"Skill Inspector for " + id}>
    <div className="row wrap">
      <h2>Skill Inspector</h2>
      <span className="badge">v{skill.version}</span><span className="badge">{skill.category}</span>
      {skill.tags.map(tag => <span className="badge" key={tag}>#{tag}</span>)}
      {skill.recommended_personas.map((p, i) => <span className="badge skill-persona" key={i}>{p}</span>)}
    </div>
    <div className="skill-tabs row wrap" role="tablist" aria-label="Skill documents">
      {tabs.map((label, i) => <button key={i} role="tab" id={uid + "-" + i}
        aria-selected={tab === i} aria-controls={uid} tabIndex={tab === i ? 0 : -1}
        onClick={() => setTab(i)} onKeyDown={event => {
          const next = { ArrowRight: (i + 1) % tabs.length, ArrowLeft: (i + tabs.length - 1) % tabs.length,
            Home: 0, End: tabs.length - 1 }[event.key];
          if (next === undefined) return;
          event.preventDefault();
          setTab(next);
          document.getElementById(uid + "-" + next)?.focus();
        }}>{label}</button>)}
    </div>
    <div role="tabpanel" id={uid} aria-labelledby={uid + "-" + tab}>
      {reference && <code>{reference.path} · {reference.bytes} bytes</code>}
      {component.error ? <div role="alert">{component.error} <button onClick={component.refresh}>Retry</button></div>
        : text === undefined ? <p role="status">Loading reference…</p>
        : <pre tabIndex={0}>{text || "This document is empty."}</pre>}
    </div>
  </section>;
}

type CatalogData = { skills: Skill[]; enabled_extensions: string[] };
type SelectionResult = SkillSyncResult & Pick<ProjectSkills, "enabled_extensions">;

function Catalog({ pid }: { pid: string }) {
  const path = "/projects/" + encodeURIComponent(pid) + "/skills";
  const [data, setData] = useState<CatalogData>();
  const [category, setCategory] = useState<SkillCategory | "All">("All");
  const [search, setSearch] = useState("");
  const [open, setOpen] = useState("");
  const [busy, setBusy] = useState(false);
  const [synced, setSynced] = useState(false);
  const [failure, setFailure] = useState<{ message: string; selection?: string[] }>();
  const [loadError, setLoadError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let current = true;
    setLoadError("");
    const request = pid ? api<ProjectSkills>(path)
      : api<Skill[]>("/skills").then(skills => ({ skills, enabled_extensions: [] }));
    request.then(result => { if (current) setData(result); },
      error => { if (current) setLoadError(describe(error)); });
    return () => { current = false; };
  }, [path, pid, revision]);

  const enabled = data?.enabled_extensions ?? [];
  const query = search.trim().toLowerCase();
  const visible = data?.skills.filter(s => (category === "All" || category === s.category) &&
    [s.id, s.name, s.description, ...s.tags].some(value => value.toLowerCase().includes(query)));

  async function save(selection?: string[]) {
    if (!pid || busy || !data) return;
    setBusy(true);
    setFailure(undefined);
    setSynced(false);
    try {
      const confirmed = selection
        ? (await api<SelectionResult>(path, "PUT", { enabled_extensions: selection })).enabled_extensions
        : (await post<SkillSyncResult>(path + "/sync")).synced;
      setData({ ...data, enabled_extensions: confirmed });
      setSynced(true);
    } catch (error) {
      // A failed managed-copy refresh can follow a successful atomic save.
      const committed = error instanceof RequestError && error.envelope.error.code === "skills_sync_failed";
      setFailure({ message: describe(error), selection: committed ? undefined : selection });
      setData(undefined);
      setRevision(v => v + 1);
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel stack skill-catalog">
    <header className="row wrap">
      <h2>{pid ? "Project skills" : "Installed skills"}</h2>
      {pid && data && <span className="badge skill-count">{enabled.length}/{data.skills.length} enabled</span>}
      <span className="grow" role="status">{busy ? "Syncing…" : synced ? "Synced" : ""}</span>
      <button disabled={!pid || busy || !data} onClick={() => save()}>Sync skills</button>
    </header>
    {!pid && <p>Select a project to change enabled skills.</p>}
    <input className="skill-search" type="search" aria-label="Search skills" value={search}
      placeholder="Search by name, description or tag" onChange={e => setSearch(e.target.value)} />
    <div className="row wrap skill-chips" role="group" aria-label="Filter skills by category">
      {(["All", ...skillCategories] as const).map(c => <button key={c} aria-pressed={category === c}
        onClick={() => setCategory(c)}>{c}</button>)}
    </div>
    {failure && <div role="alert">{failure.selection ? "Save failed" : "Sync failed"} · {failure.message}{" "}
      <button disabled={busy || !data} onClick={() => save(failure.selection)}>
        {failure.selection ? "Retry save" : "Retry sync"}
      </button></div>}
    {loadError ? <div role="alert">{loadError} <button onClick={() => setRevision(v => v + 1)}>Retry loading</button></div>
      : !data ? <p role="status">Loading skills…</p>
      : !visible?.length ? <p>{data.skills.length ? "No skills match these filters." : "No skills installed."}</p>
      : visible.map(skill => <article className="skill-row" key={skill.id}>
        <div className="skill-summary">
          {pid && <input type="checkbox" aria-label={"Enable " + skill.name} disabled={busy}
            checked={enabled.includes(skill.id)} onChange={e => save(e.target.checked
              ? [...enabled, skill.id] : enabled.filter(id => id !== skill.id))} />}
          <div className="grow">
            <div className="row wrap"><b>{skill.name}</b><span className="badge">{skill.category}</span></div>
            {skill.name !== skill.id && <code>{skill.id}</code>}
            <p>{skill.description}</p>
          </div>
          <button aria-expanded={open === skill.id} aria-label={(open === skill.id ? "Close " : "Inspect ") + skill.name}
            onClick={() => setOpen(open === skill.id ? "" : skill.id)}>{open === skill.id ? "Close" : "Inspect"}</button>
        </div>
        {open === skill.id && <Inspector id={skill.id} />}
      </article>)}
  </section>;
}

const presets = {
  OpenRouter: ["openai_compat", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"],
  OpenAI: ["openai_compat", "https://api.openai.com/v1", "OPENAI_API_KEY"],
  Anthropic: ["anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"],
  Gemini: ["gemini", "https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY"],
  Ollama: ["ollama", "http://127.0.0.1:11434", ""],
  "Custom ACP": ["", "", ""],
} as const;
type Preset = keyof typeof presets;
const envName = /^[A-Z][A-Z0-9_]{1,63}$/;

function AddProvider({ close, saved }: { close: () => void; saved: () => void }) {
  const [preset, setPreset] = useState<Preset>("OpenRouter");
  const [kind, setKind] = useState<ProviderInfo["kind"]>("direct_api");
  const [type, setType] = useState<string>("openai_compat");
  const [env, setEnv] = useState<string>(presets.OpenRouter[2]);
  const { run, busy, error } = useAction();
  const direct = kind === "direct_api";
  const invalid = !!env && !envName.test(env);
  const custom = preset === "Custom ACP";
  return <dialog className="provider-dialog" aria-labelledby="add-provider-title"
    ref={el => { if (el && !el.open) el.showModal(); }} onClose={close}
    onCancel={e => { if (busy) e.preventDefault(); }}>
    <form className="stack" autoComplete="off" onSubmit={e => {
      e.preventDefault();
      if ((direct && invalid) || busy) return;
      const data = new FormData(e.currentTarget);
      const field = (key: string) => String(data.get(key) ?? "").trim();
      void run(async () => {
        await post<ProviderInfo>("/providers", {
          id: field("id"), label: field("label") || undefined, kind,
          ...(direct ? { provider_type: type, base_url: field("base_url"), api_key_env: env || undefined }
            : { command: field("command"), args: field("args").split(/\r?\n/).filter(Boolean) }),
          default_model: field("default_model") || undefined,
          models: field("models").split(",").map(s => s.trim()).filter(Boolean),
        });
        saved();
        close();
      });
    }}>
      <h2 id="add-provider-title">Add Provider</h2>
      <div className="row wrap skill-chips" role="group" aria-label="Provider presets">
        {(Object.keys(presets) as Preset[]).map(name => <button key={name} type="button" disabled={busy}
          aria-pressed={preset === name} onClick={() => {
            setPreset(name);
            setKind(name === "Custom ACP" ? "acp" : "direct_api");
            setType(presets[name][0] || "openai_compat");
            setEnv(presets[name][2]);
          }}>{name}</button>)}
      </div>
      <div key={preset} className="provider-fields">
        <label>Provider ID<input required name="id" pattern="^[a-zA-Z0-9_\-]{1,64}$"
          defaultValue={custom ? "" : preset.toLowerCase()} /></label>
        <label>Label<input name="label" maxLength={80} defaultValue={custom ? "" : preset} /></label>
        <label>Kind<select value={kind} onChange={e => setKind(e.target.value as ProviderInfo["kind"])}>
          <option value="direct_api">Direct API</option><option value="acp">ACP</option>
        </select></label>
        {direct ? <>
          <label>Provider type<select value={type} onChange={e => setType(e.target.value)}>
            <option value="openai_compat">OpenAI compatible</option><option value="anthropic">Anthropic</option>
            <option value="gemini">Gemini</option><option value="ollama">Ollama</option>
          </select></label>
          <label className="wide">Base URL<input name="base_url" type="url" required pattern="https?://.+"
            defaultValue={presets[preset][1]} /></label>
          <label className="wide">API key environment variable
            <input name="api_key_env" value={env} onChange={e => setEnv(e.target.value)}
              aria-invalid={invalid} pattern={envName.source} required={type !== "ollama"} spellCheck={false} />
            <span className="warn">Env variable name only — never paste raw API keys!</span>
            {invalid && <span role="alert">Use 2–64 uppercase letters, digits or underscores, starting with a letter.</span>}
          </label>
        </> : <>
          <label>Command<input name="command" required placeholder="Executable path" /></label>
          <label className="wide">Arguments (one per line)<textarea name="args" rows={2} /></label>
        </>}
        <label>Default model<input name="default_model" maxLength={160} /></label>
        <label>Models (comma-separated)<input name="models" /></label>
      </div>
      <div role="alert">{error}</div>
      <div className="row">
        <button type="button" disabled={busy} onClick={e => e.currentTarget.closest("dialog")?.close()}>Cancel</button>
        <button className="primary grow" disabled={busy || (direct && invalid)}>{busy ? "Adding…" : "Add Provider"}</button>
      </div>
    </form>
  </dialog>;
}

type Probe = { available: boolean; source: string; model_count: number; reason: string | null };

function Providers({ refresh }: { refresh: () => void }) {
  const { providers, catalogs, loading, error } = useProviders();
  const [adding, setAdding] = useState(false);
  const [testing, setTesting] = useState("");
  const [probe, setProbe] = useState<Probe>();
  const action = useAction();
  const busy = action.busy || loading;
  function changed() {
    refresh();
    void loadProviders();
  }
  return <section className="stack">
    <header className="row wrap">
      <h2 className="grow">Providers &amp; Models</h2>
      {loading && <span role="status">Loading models…</span>}
      <button className="primary" onClick={() => setAdding(true)}>+ Add Provider</button>
    </header>
    {adding && <AddProvider close={() => setAdding(false)} saved={changed} />}
    {error && <div role="alert">{error} <button onClick={() => loadProviders()}>Retry</button></div>}
    <div role="alert">{action.error}</div>
    {!providers.length && !loading && !error && <p>No providers configured.</p>}
    <div className="provider-grid">
      {providers.map(p => {
        const catalog = catalogs[p.id];
        const path = "/providers/" + encodeURIComponent(p.id);
        const requiresEnv = p.kind === "direct_api" && p.provider_type !== "ollama";
        return <article className="provider-card panel stack" key={p.id}>
          <div className="row wrap">
            <h2 className="grow"><i className={p.available ? "dot" : "dot amber"} />{p.label}</h2>
            <span className="badge">{p.kind === "acp" ? "ACP" : "Direct API"}</span>
          </div>
          <code>{p.id}{p.provider_type && " · " + p.provider_type}</code>
          <div className="row wrap">
            <span className={p.available ? "pass" : "warn"}>{p.available ? "Available" : "Unavailable"}</span>
            {catalog && <span className="badge" title={catalog.discovered_at}>{catalog.models.length} models · {catalog.source}</span>}
          </div>
          {(p.api_key_env || requiresEnv) && <div className="row wrap">
            <code>{p.api_key_env}</code>
            <span className={p.env_set ? "pass" : "warn"}>{p.env_set ? "ENV SET" : "MISSING ENV"}</span>
          </div>}
          {(p.reason || catalog?.error) && <p>{p.reason || catalog?.error}</p>}
          {testing === p.id && <div role="status" className={probe?.available ? "pass" : "warn"}>
            {probe ? [probe.available ? "Test passed" : "Test failed", probe.model_count + " models", probe.source, probe.reason]
              .filter(Boolean).join(" · ") : action.busy && "Testing…"}
          </div>}
          <div className="row wrap provider-actions">
            <button disabled={busy} onClick={() => action.run(async () => {
              setTesting(p.id);
              setProbe(undefined);
              setProbe(await post<Probe>(path + "/test"));
              await loadProviders(false, p.id);
            })}>Test</button>
            <button disabled={busy} onClick={() => { setTesting(""); void loadProviders(true, p.id); }}>Refresh Models</button>
            <button className="delete-provider" disabled={busy} onClick={() => {
              if (!window.confirm("Delete provider " + p.id + "?")) return;
              void action.run(async () => {
                try { await del<{ deleted: string }>(path); }
                catch (e) {
                  if (e instanceof RequestError && e.envelope.error.code === "provider_in_use")
                    throw new Error(p.id + " is in use. Reassign its tasks and roles in Task & Role Routing first.");
                  throw e;
                }
                changed();
              });
            }}>Delete</button>
          </div>
        </article>;
      })}
    </div>
  </section>;
}

const tasks = ["chat", "analysis", "hypothesis", "review", "journal"];
const roles = ["solo", "lead", "worker", "verifier"];

function TaskRow({ name, agents, route }: { name: string; agents: string[]; route?: Routing["tasks"][string] }) {
  const { catalogs } = useProviders();
  const [agent, setAgent] = useState(route?.agent ?? agents[0]);
  const list = useId();
  return <div className="task-route">
    <b>{name}</b>
    <label>Agent<select required name={name} value={agent} onChange={e => setAgent(e.target.value)}>
      {agents.map(id => <option key={id}>{id}</option>)}
    </select></label>
    <label>Model<input required name={name + "-model"} maxLength={160} defaultValue={route?.model ?? "default"} list={list} />
      <datalist id={list}><option value="default" />
        {catalogs[agent]?.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
      </datalist>
    </label>
    <label>Effort<select name={name + "-effort"} defaultValue={route?.effort ?? "medium"}>
      {effortTiers.map(tier => <option key={tier}>{tier}</option>)}
    </select></label>
  </div>;
}

function RoutingForm({ status, refresh }: { status: Status; refresh: () => void }) {
  const [notice, setNotice] = useState("");
  const { run, busy, error } = useAction();
  const agents = Object.keys(status.adapters);
  return <form className="panel stack" key={JSON.stringify(status.routing)} onChange={() => setNotice("")}
    onSubmit={e => {
      e.preventDefault();
      const form = new FormData(e.currentTarget);
      const assignments = Object.fromEntries(tasks.map(k => [k, {
        agent: form.get(k), model: form.get(k + "-model"), effort: form.get(k + "-effort"),
      }]));
      const roleAgents = Object.fromEntries(roles.map(k => [k, form.get(k)]));
      void run(async () => {
        await api("/routing", "PUT", { tasks: assignments, orchestration: { roles: roleAgents } });
        setNotice("Routing saved.");
        refresh();
      });
    }}>
    <h2>Task routing</h2>
    {tasks.map(name => <TaskRow key={name} name={name} agents={agents} route={status.routing.tasks[name]} />)}
    <h2>Role routing</h2>
    <div className="provider-fields">
      {roles.map(name => <label key={name}>{name}<select required name={name} defaultValue={status.routing.roles[name]}>
        {agents.map(id => <option key={id}>{id}</option>)}
      </select></label>)}
    </div>
    <div role="alert">{error}</div>
    {notice && <output>{notice}</output>}
    <button className="primary" disabled={busy || !agents.length}>Save routing</button>
  </form>;
}

const sections = ["Skills Catalog", "Providers & Models", "Task & Role Routing"];
export function SkillsPanel({ pid, status, refresh }: { pid: string; status?: Status; refresh: () => void }) {
  const [section, setSection] = useState(0);
  return <div className="stack">
    <h1>Skills &amp; Routing</h1>
    <div className="hub-tabs row wrap" role="group" aria-label="Skills and routing sections">
      {sections.map((name, i) => <button key={name} aria-pressed={section === i} onClick={() => setSection(i)}>{name}</button>)}
    </div>
    <div hidden={section !== 0}><Catalog key={pid} pid={pid} /></div>
    {section === 1 && <Providers refresh={refresh} />}
    {section === 2 && (status ? <RoutingForm status={status} refresh={refresh} /> : <p>Loading routing…</p>)}
  </div>;
}
