import { useCallback, useEffect, useRef, useState } from "react";
import { api, connectEvents, describe, post, useEvents, useResource, type Connection } from "../lib/api";
import { desktop, isDesktop } from "../lib/desktop";
import { SubmissionStatus, submissionStatus } from "../lib/submission";
import type { Ack, AutoApproveState, BridgeFeedback, BridgeOverview, Command, Dashboard, Health, Note, PendingWrite, Project, Status, Thread, View } from "../lib/types";
import { SkillsPanel } from "../features/skills/SkillsPanel";
import { GatesPanel } from "../features/gates/GatesPanel";
import { ThreadPanel } from "../features/threads/ThreadPanel";
import { ApprovalsPanel } from "../features/approvals/ApprovalsPanel";
import { WebTabsHost, type WebTabsHandle } from "../features/webtabs/WebTabsHost";
import { destination, groups, Icon, views } from "./routes";
import { ScopeBar } from "../components/ScopeBar";
import { CommandPalette, type Entry } from "../components/CommandPalette";
import { ActivityProvider, JobsPill, LiveJobsDrawer } from "../components/LiveJobsDrawer";
import { BrainSessionModal } from "../components/BrainSessionModal";
import { SessionContext, SessionRequiredBanner } from "../components/SessionRequiredBanner";
import { useStudioContext } from "../lib/useStudioContext";
import { draft, rowList } from "../lib/studioApi";
import type { QuantRoute as Route } from "../lib/types";
import { useStudio } from "../features/quant/shared";
import { CommandCenterView } from "../features/quant/CommandCenterView";
import { DataCatalogView } from "../features/quant/DataCatalogView";
import { AiMissionsView } from "../features/quant/AiMissionsView";
import { MasterRegularView } from "../features/quant/MasterRegularView";
import { MasterSuperView } from "../features/quant/MasterSuperView";
import { SimulateRescueView } from "../features/quant/SimulateRescueView";
import { AutopilotView } from "../features/quant/AutopilotView";
import { PortfolioOpsView } from "../features/quant/PortfolioOpsView";
import { WorkspaceHubView } from "../features/quant/WorkspaceHubView";

const LAST_PROJECT_KEY = "ace_lab.last_project_id";

function readLastProjectId(): string {
  try {
    return window.localStorage.getItem(LAST_PROJECT_KEY) ?? "";
  } catch {
    return "";
  }
}

function writeLastProjectId(id: string): void {
  try {
    window.localStorage.setItem(LAST_PROJECT_KEY, id);
  } catch {}
}

function NoteSplit({ pid, revision }: { pid: string; revision: number }) {
  const path = "/projects/" + pid + "/notes";
  const notes = useResource<Note[]>(path, revision);
  const [slug, setSlug] = useState("");
  const selected = slug || notes.data?.[0]?.slug;
  const note = useResource<{ content: string }>(selected ? path + "/" + encodeURIComponent(selected) : "", revision);
  return <aside className="reference stack">
    <small>Reference note</small>
    <div role="alert">{note.error || notes.error}</div>
    {selected ? <>
      <select aria-label="Reference note" value={selected} onChange={e => setSlug(e.target.value)}>
        {notes.data?.map(n => <option key={n.slug}>{n.slug}</option>)}
      </select>
      <pre>{note.data?.content}</pre>
    </> : <p>No notes yet.</p>}
  </aside>;
}

function useOverview() {
  const [data, setData] = useState<BridgeOverview | null>();
  const request = useRef<Promise<void>>();
  const version = useRef(0);
  const refresh = useCallback(() => {
    ++version.current;
    if (request.current) return;
    const check = async () => {
      while (version.current) {
        const ticket = version.current;
        const result = await api<BridgeOverview>("/bridge/katyusha/overview").catch(() => null);
        if (ticket !== version.current) continue;
        setData(result);
        break;
      }
      request.current = undefined;
    };
    request.current = check();
  }, []);
  useEffect(() => {
    refresh();
    const timer = window.setInterval(() => { if (!request.current) refresh(); }, 30000);
    return () => { clearInterval(timer); version.current = 0; };
  }, [refresh]);
  return { data, refresh };
}

export function App() {
  const [sessionRevision, reload] = useState(0);
  const [login, setLogin] = useState(false);
  return <SessionContext.Provider value={{ signIn: () => setLogin(true), revision: sessionRevision }}>
    <Shell login={login} setLogin={setLogin} reload={() => reload(v => v + 1)} />
  </SessionContext.Provider>;
}

function Shell({ login, setLogin, reload }: { login: boolean; setLogin: (open: boolean) => void; reload: () => void }) {
  const [connection, setConnection] = useState<Connection>("connecting");
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(v => v + 1), []);
  const health = useResource<Health>("/healthz");
  const system = useResource<Status>("/status");
  const bridge = useOverview();
  const [feedback, setFeedback] = useState<{ pid: string; value: BridgeFeedback }>();
  const projects = useResource<Project[]>("/projects");
  const [storedProjectId] = useState<string>(readLastProjectId);
  const [projectId, setProjectId] = useState("");
  const restoredId = projects.data?.some(p => p.id === storedProjectId)
    ? storedProjectId
    : (health.data?.last_project_id && projects.data?.some(p => p.id === health.data?.last_project_id)
      ? health.data.last_project_id
      : "");
  const readyToFallback = Boolean(restoredId || health.data !== undefined || health.error);
  const pid = projectId || restoredId || (readyToFallback ? projects.data?.[0]?.id ?? "" : "");
  useEffect(() => { if (pid) writeLastProjectId(pid); }, [pid]);
  const currentProject = useRef(pid);
  currentProject.current = pid;
  const project = projects.data?.find(p => p.id === pid);
  const writes = useResource<PendingWrite[]>(pid && "/projects/" + pid + "/pending-writes", revision);
  const autoApprove = useResource<AutoApproveState>(pid && `/projects/${encodeURIComponent(pid)}/auto-approve`, revision);
  const submitStatus = submissionStatus(autoApprove.data?.policy);
  const pending = writes.data?.filter(w => w.status === "pending").length;
  const [thread, setThread] = useState<Thread>();
  const [rail, setRail] = useState<"chat" | "approvals">("chat");
  const [route, setRoute] = useState<Route>("overview");
  const [tabs, setTabs] = useState<Route[]>(["overview"]);
  const [sections, setSections] = useState<Partial<Record<Route, string>>>({});
  const [note, setNote] = useState<string | null>(null);
  const [gate, setGate] = useState<string | null>(null);
  const [sidebar, setSidebar] = useState<"expanded" | "collapsed" | "hidden">("expanded");
  const [assistant, setAssistant] = useState(true);
  const [width, setWidth] = useState(360);
  const [palette, setPalette] = useState(false);
  const [jobsDrawer, setJobsDrawer] = useState(false);
  const [recent, setRecent] = useState<string[]>(["view-overview"]);
  const [scope, setScope] = useState(false);
  const [prefill, setPrefill] = useState<{ id: number; text: string } | null>(null);
  const [extraOverlays, setExtraOverlays] = useState(0);
  const studio = useStudioContext(pid, connection === "live");
  const { ctx, update } = studio;
  const jobs = useStudio("meta/jobs", 12000);
  const session = bridge.data?.session;
  const activeJobs = rowList(jobs.data, "jobs")?.filter(j => ["QUEUED", "RUNNING", "PENDING", "CANCELLING"].includes(String(j.status).toUpperCase()));
  const [dashboard, setDashboard] = useState<string | null>(null);
  const [webTab, setWebTab] = useState<string | null>(null);
  const [modal, setModal] = useState(false);
  const [split, setSplit] = useState(false);
  const [warning, setWarning] = useState("");
  const web = useRef<WebTabsHandle>(null);
  const sync = useRef(Promise.resolve());
  const adapters = Object.entries(system.data?.adapters ?? {});
  const overlayCount = [modal, palette, login, scope, jobsDrawer].filter(Boolean).length + extraOverlays;
  const tabRef = useRef<HTMLDivElement>(null);
  useEffect(() => { tabRef.current?.scrollIntoView({ block: "nearest", inline: "nearest" }); }, [route]);
  useEffect(() => {
    // Wave 1D pickers and provider dialogs own their open state.
    const count = () => setExtraOverlays(Array.from(document.querySelectorAll(".model-popup, .provider-dialog[open]"))
      .filter(el => !el.closest("[hidden]")).length);
    const observer = new MutationObserver(count);
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open", "hidden"] });
    count();
    return () => observer.disconnect();
  }, []);
  function toggleLeft() { setSidebar(old => old === "hidden" ? "expanded" : "hidden"); }
  function toggleRight() { setAssistant(old => !old); }
  function openThread(t: Thread) { setThread(t); setAssistant(true); setRail("chat"); refresh(); }
  function openApprovals() { setAssistant(true); setRail("approvals"); }
  function resize(value: number) { setWidth(Math.max(320, Math.min(560, value))); }
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (!e.ctrlKey || e.isComposing || e.defaultPrevented || e.shiftKey) return;
      if (e.key.toLowerCase() === "k" && !e.altKey) setPalette(true);
      else if (e.key.toLowerCase() === "b" && !overlayCount) e.altKey ? toggleRight() : toggleLeft();
      else return;
      e.preventDefault();
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [overlayCount]);

  function navigate(next: Route, section?: string) {
    if (currentProject.current !== pid) return;
    setRoute(next);
    setTabs(old => old.includes(next) ? old : [...old, next]);
    if (section) setSections(old => ({ ...old, [next]: section }));
    setRecent(old => ["view-" + next, ...old.filter(id => id !== "view-" + next)].slice(0, 5));
    setWarning("");
  }
  function selectProject(id: string) {
    if (id) writeLastProjectId(id);
    navigate("workspace", "projects");
    if (id !== pid) {
      currentProject.current = id;
      setThread(undefined);
      setPrefill(null);
      setNote(null);
      setGate(null);
      setDashboard(null);
      setFeedback(undefined);
      setScope(false);
      setProjectId(id);
      setSections({});
      setSplit(false);
    }
  }
  function ask(text: string) {
    setAssistant(true);
    setRail("chat");
    setPrefill(old => ({ id: (old?.id ?? 0) + 1, text }));
  }
  async function stageAgent(expr: string) {
    if (!ctx || !expr.trim() || expr.trim().length > 4000) {
      setWarning(ctx ? "A draft must contain 1–4000 characters." : "Project context is unavailable.");
      return;
    }
    if (await update(c => ({ draft_expressions: [...c.draft_expressions, draft(expr, "agent")] })))
      navigate("alpha", "missions");
  }
  async function openWeb(url: string) {
    navigate("webtabs");
    if (!web.current) throw new Error("Web tabs unavailable");
    await web.current.open(url);
  }
  async function command(source: string, cmd: Command) {
    const ack: Ack = { command_id: cmd.command_id, status: "applied" };
    try {
      if (!source || currentProject.current !== source) throw new Error("Project changed");
      const { target, payload } = cmd;
      switch (cmd.action) {
        case "navigate": {
          const [next, section] = destination(target);
          const selection = typeof payload?.selected_item_id === "string" ? payload.selected_item_id : null;
          if (section === "notes") setNote(selection);
          if (section === "gates") setGate(selection);
          navigate(next, section);
          break;
        }
        case "select_project":
          if (!projects.data?.some(p => p.id === target)) throw new Error("Unknown project");
          selectProject(target);
          break;
        case "open_dashboard": {
          const dashboards = await api<Dashboard[]>("/projects/" + source + "/dashboards");
          if (currentProject.current !== source) throw new Error("Project changed");
          if (!dashboards.some(d => d.slug === target)) throw new Error("Unknown dashboard");
          setDashboard(target);
          navigate("workspace", "dashboards");
          break;
        }
        case "open_studio":
          if (payload !== undefined && Object.keys(payload).length) throw new Error("Unexpected payload");
          navigate(...destination(target, true));
          break;
        case "open_webtab": await openWeb(typeof payload?.url === "string" ? payload.url : target); break;
        default: throw new Error("Unsupported UI command");
      }
    } catch (err) {
      ack.status = "rejected";
      ack.reason = cmd.action === "open_studio" ? "Invalid or unavailable Studio destination" : describe(err);
    }
    await post("/ui-context/" + encodeURIComponent(source) + "/ack", ack);
  }

  useEvents(e => {
    if (e.event === "auto_approve.updated") {
      if (e.data.project_id === pid) autoApprove.refresh();
      return;
    }
    if (e.event === "ui.cmd" && e.project_id && e.project_id !== pid) {
      void command(e.project_id, e.data).catch(error => setWarning(describe(error)));
      return;
    }
    if (!pid || e.project_id !== pid || e.event === "studio.context" || e.event === "job.updated") return;
    if (e.event === "ui.cmd") void command(pid, e.data).catch(e => setWarning(describe(e)));
    else if (e.event !== "thread.delta" && e.event !== "ui.ack" &&
      !(e.event === "thread.status" && e.data.status === "running")) refresh();
  });
  useEffect(() => connectEvents(setConnection), []);
  useEffect(() => {
    const timer = window.setInterval(() => {
      health.refresh();
      if (!projects.data) projects.refresh();
      if (!system.data) system.refresh();
    }, 30000);
    return () => clearInterval(timer);
  }, [projects.data, system.data]);
  useEffect(() => {
    if (connection === "live") { refresh(); projects.refresh(); health.refresh(); }
  }, [connection]);
  const activeTab = route === "webtabs" ? webTab ?? route : sections[route] || route;
  const visible = route === "workspace" && activeTab === "dashboards" ? dashboard : null;
  const selected = activeTab === "notes" ? note : activeTab === "gates" ? gate : null;
  useEffect(() => {
    if (!pid) return;
    const view: View = { route, active_tab: activeTab, selected_item_id: selected,
      visible_dashboard: visible, active_thread_id: thread?.id ?? null, active_rail: assistant ? rail : "hidden" };
    // Serialize updates so an older, slower PUT cannot replace the latest screen.
    sync.current = sync.current.then(async () => {
      await api("/ui-context/" + pid + "/view", "PUT", view);
    }).catch(e => setWarning(describe(e)));
  }, [pid, route, activeTab, selected, visible, thread?.id, rail, assistant, connection]);

  const entries: Entry[] = [
    ...groups.flatMap(([, routes]) => routes.map((key): Entry => ({
      id: "view-" + key, label: views[key][0], icon: <Icon route={key} />, run: () => navigate(key),
      filter: key === "skills" || key === "webtabs" ? "Web & Agents" : "Views",
    }))),
    { id: "templates", label: "Launch AI Mission", filter: "Quant Actions", run: () => navigate("alpha", "missions") },
    { id: "live-jobs", label: "Open Live Jobs & Activity Monitor", filter: "Quant Actions", run: () => setJobsDrawer(true) },
    { id: "master-switch", label: "Switch Master Regular strategy", filter: "Quant Actions", run: () => navigate("master", "switch") },
    { id: "master-quote", label: "Preflight & quote Master run", filter: "Quant Actions", run: () => navigate("master", "quote") },
    { id: "super-open", label: "Open Master SuperAlphas", filter: "Quant Actions", run: () => navigate("super", "studio") },
    { id: "super-map", label: "Open SuperAlpha 8×8 MAP-Elites", filter: "Quant Actions", run: () => navigate("super", "engines") },
    { id: "skills-sync", label: "Sync project skills (13/13)", filter: "Web & Agents", run: () => { if (pid) void post(`/projects/${encodeURIComponent(pid)}/skills/sync`).then(() => { refresh(); navigate("skills"); }); } },
    { id: "agent-brief", label: "Ask Agent: Executive Brief", filter: "Web & Agents", run: () => ask("Call ace_lab_lab_overview and give me a concise executive brief of active Regular & SuperAlpha runs, pending approvals, and the best next research step.") },
    { id: "results", label: "Inspect simulation results", filter: "Quant Actions", run: () => navigate("master", "history") },
    { id: "approvals", label: "Review approvals", filter: "Web & Agents", run: openApprovals },
    { id: "login", label: "Sign in to BRAIN", filter: "Quant Actions", run: () => setLogin(true) },
    { id: "left", label: "Toggle sidebar", filter: "Views", run: toggleLeft, shortcut: "Ctrl+B" },
    { id: "right", label: "Toggle assistant", filter: "Web & Agents", run: toggleRight, shortcut: "Ctrl+Alt+B" },
    { id: "diagnostics", label: "Environment diagnostics", filter: "Views", run: () => setModal(true) },
    ...(projects.data ?? []).map((p): Entry => ({ id: "project-" + p.id, label: p.name, filter: "Projects", run: () => selectProject(p.id) })),
  ];

  function view(key: Route) {
    const section = sections[key];
    const local = { section, choose: (value: string) => navigate(key, value) };
    if (key === "workspace") return <WorkspaceHubView {...local} pid={pid} projects={projects.data ?? []}
      selection={note} onSelect={setNote} revision={revision} select={selectProject} refresh={() => { projects.refresh(); refresh(); }}
      slug={dashboard} chooseDashboard={setDashboard} open={url => void openWeb(url).catch(e => setWarning(describe(e)))} />;
    if (key === "skills") return <SkillsPanel pid={pid} status={system.data} refresh={system.refresh} />;
    if (!pid) return <button onClick={() => navigate("workspace")}>Create a project to get started</button>;
    if (!ctx) return studio.error ? null : <p role="status">Loading research context…</p>;
    const common = { ctx, update, ask, go: (next: Route, target?: string) =>
      navigate(next, next === "alpha" ? target ?? "missions" : target) };
    switch (key) {
      case "overview": return <CommandCenterView {...common} projectId={pid} title={project?.name} bridge={bridge.data}
        jobs={jobs} activeJobs={activeJobs} pending={pending} openApprovals={openApprovals} />;
      case "data": return <DataCatalogView {...common} />;
      case "alpha": return <AiMissionsView {...common} {...local} projectId={pid} status={system.data} revision={revision}
        onOpenThread={openThread} openApprovals={openApprovals} />;
      case "master": return <MasterRegularView {...common} {...local} projectId={pid} refreshJobs={jobs.refresh}
        activeJobs={activeJobs} active={route === key} />;
      case "super": return <MasterSuperView {...common} {...local} projectId={pid} active={route === key} />;
      case "simulate": return <SimulateRescueView {...common} section={section} refreshJobs={jobs.refresh}
        activeJobs={activeJobs} active={route === key} />;
      case "autopilot": return <AutopilotView {...common} {...local} active={route === key} />;
      case "portfolio": return <PortfolioOpsView {...common} {...local} projectId={pid}>
        <GatesPanel pid={pid} selected={gate} select={setGate} bridge={bridge.data ?? undefined}
          rows={writes.data ?? []} feedback={feedback?.pid === pid ? feedback.value : undefined} probe={bridge.refresh} revision={revision} />
      </PortfolioOpsView>;
    }
  }

  return <SubmissionStatus.Provider value={submitStatus}>
    <ActivityProvider projectId={pid} revision={revision}><div className="app" data-sidebar={sidebar} style={{
    gridTemplateColumns: (sidebar === "expanded" ? 192 : sidebar === "collapsed" ? 52 : 0) +
      "px minmax(0, 1fr) " + (assistant ? width : 0) + "px",
  }}>
    <header className="titlebar row">
      <div className="brand row">
        <svg width="23" height="23" viewBox="0 0 28 28" fill="none" aria-hidden>
          <path d="M2 23 13 4h3l11 19h-6L14.5 11 8 23Z" fill="var(--green-bright)" />
          <path d="M11 23l3.5-6 3.5 6Z" fill="currentColor" />
        </svg>ACE Lab <small>OS</small>
      </div>
      <button className="project-pill" onClick={() => navigate("workspace", "projects")}>{project?.name ?? "No project"}</button>
      <div className="grow" />
      <button className="command row pill" onClick={() => setPalette(true)} aria-keyshortcuts="Control+k">
        <Icon route="search" /><span className="grow">Search or run a command</span><kbd>Ctrl+K</kbd>
      </button>
      <div className="grow" />
      <ScopeBar ctx={ctx} update={update} open={scope} toggle={setScope} />
      <button className="pill" onClick={() => setLogin(true)}>
        <i className={session?.ok ? "dot" : "dot amber"} />BRAIN · {session?.ok ? session.remaining_human || "Active" : "Sign in"}
      </button>
      <JobsPill fallback={activeJobs?.length ?? bridge.data?.capabilities?.active_jobs ?? 0}
        open={jobsDrawer} toggle={() => setJobsDrawer(open => !open)} />
      {autoApprove.data?.policy.kill_switch
        ? <button className="pill fail" title="Kill Switch active — open Approvals" onClick={openApprovals}>Kill Switch</button>
        : autoApprove.data?.policy.enabled &&
          <button className="pill pass" title={`Auto-Approve active · ${submitStatus} — open Approvals`} onClick={openApprovals}>
            <i className="dot pulse-dot" />Auto-Approve
          </button>}
      <button className="icon" aria-label="Toggle left sidebar" title="Toggle left sidebar (Ctrl+B)" onClick={toggleLeft}><Icon route="left" /></button>
      <button className="icon" aria-label="Toggle assistant" title="Toggle assistant (Ctrl+Alt+B)" onClick={toggleRight}><Icon route="right" /></button>
      <button className="icon" aria-label="Environment diagnostics" title="Environment diagnostics" onClick={() => setModal(true)}><Icon route="diagnostics" /></button>
      {isDesktop() && <div className="window-buttons">
        <button aria-label="Minimize" onClick={desktop.window.minimize}>─</button>
        <button aria-label="Toggle maximize" onClick={desktop.window.toggleMaximize}>□</button>
        <button aria-label="Close window" onClick={desktop.window.close}>×</button>
      </div>}
    </header>
    <nav hidden={sidebar === "hidden"} aria-label="Research views">
      {groups.map(([name, routes]) => <section key={name}><small>{name}</small>
        {routes.map(r => <button key={r} className="row" title={views[r][0]} aria-label={views[r][0]}
          aria-current={r === route ? "page" : undefined} onClick={() => navigate(r, r === "portfolio" ? "rankings" : undefined)}>
          <Icon route={r} /><span>{views[r][0]}</span></button>)}
      </section>)}
      <div className="grow" />
      <section className="utilities">
        <button className="row" title="Diagnostics" onClick={() => setModal(true)}><Icon route="diagnostics" /><span>Diagnostics</span></button>
        <button className="row" title={sidebar === "collapsed" ? "Expand Sidebar" : "Collapse Sidebar"}
          onClick={() => setSidebar(sidebar === "collapsed" ? "expanded" : "collapsed")}><Icon route="left" /><span>Collapse Sidebar</span></button>
      </section>
    </nav>
    <main>
      <div className="tabbar row">
        <div className="row grow open-tabs">
          {tabs.map(t => <div className="row tab" key={t} data-active={t === route} ref={t === route ? tabRef : undefined}>
            <button className="row" onClick={() => navigate(t)}><Icon route={t} />{views[t][0]}</button>
            <button aria-label={"Close " + views[t][0]} disabled={tabs.length === 1} onClick={() => {
              const next = tabs.filter(v => v !== t);
              setTabs(next);
              if (t === route) navigate(next[tabs.indexOf(t)] ?? next.at(-1) ?? "overview");
            }}>×</button>
          </div>)}
        </div>
        <button className="split-btn" disabled={!pid} aria-pressed={split} onClick={() => setSplit(!split)}
          title="Split workspace with a reference note" aria-label="Split workspace">◫</button>
      </div>
      {(warning || projects.error) && <div role="alert">{warning || projects.error}</div>}
      <SessionRequiredBanner error={studio.error} retry={studio.retry} />
      <div className="workspace grow">
        {tabs.filter(t => t !== "webtabs").map(t =>
          <div className="editor grow" hidden={route !== t} key={pid + "/" + t}>{view(t)}</div>)}
        <WebTabsHost ref={web} active={route === "webtabs"} modalOpen={overlayCount > 0} onTab={setWebTab} />
        {split && pid && <NoteSplit key={"note" + pid} pid={pid} revision={revision} />}
      </div>
    </main>
    <aside className="rail" hidden={!assistant}>
      <div className="resize" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="Assistant width"
        aria-valuemin={320} aria-valuemax={560} aria-valuenow={width}
        onPointerDown={e => e.currentTarget.setPointerCapture(e.pointerId)}
        onPointerMove={e => { if (e.currentTarget.hasPointerCapture(e.pointerId)) resize(window.innerWidth - e.clientX); }}
        onKeyDown={e => {
          if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); resize(width + (e.key === "ArrowLeft" ? 16 : -16)); }
        }} />
      <div className="rail-tabs row">
        <button aria-pressed={rail === "chat"} onClick={() => setRail("chat")}>Assistant Chat</button>
        <button aria-pressed={rail === "approvals"} onClick={() => setRail("approvals")}>
          Approvals <span className={"count " + (pending ? "warn" : "")}>({pending ?? "—"})</span>
        </button>
      </div>
      {!pid ? <div className="rail-content"><h2>Assistant Chat</h2><p>Select a project to start a thread or review writes.</p></div> :
        <div className="rail-body" key={pid}>
          <div hidden={rail !== "chat"} className="chat">
            <ThreadPanel pid={pid} status={system.data} active={thread} select={setThread} revision={revision}
              onSendToAlphaLab={stageAgent} prefillDraft={prefill} />
          </div>
          {rail === "approvals" && <><div role="alert">{writes.error}</div>
            <ApprovalsPanel feedback={value => { if (currentProject.current === pid) setFeedback(value && { pid, value }); }}
              pid={pid} rows={writes.data ?? []} refresh={refresh} revision={revision} /></>}
        </div>}
    </aside>
    <footer className="row">
      <label className="row">Project
        <select aria-label="Active project" value={pid} onChange={e => selectProject(e.target.value)}>
          {!pid && <option value="">No project</option>}
          {projects.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>
      <span><i className={health.data?.ok ? "dot" : "dot amber"} />Backend {health.data?.ok ? "ready" : "offline"}</span>
      <span><i className={bridge.data?.status === "online" ? "dot" : "dot amber"} />Quant Engine {bridge.data?.status ?? "—"}</span>
      <div className="grow" />
      <button onClick={() => setModal(true)}>Adapters {system.data ? adapters.filter(([, a]) => a.available).length + "/" + adapters.length : "—"}</button>
      <span className={connection === "live" ? "pass" : "warn"}>WS {connection}</span>
      <button className="home" title={health.data?.ace_lab_home} onClick={() => setModal(true)}>ACE_LAB_HOME</button>
    </footer>
    <LiveJobsDrawer open={jobsDrawer} onClose={() => setJobsDrawer(false)} projectId={pid} revision={revision}
      onOpenThread={openThread} onNavigate={navigate} openApprovals={openApprovals} />
    {palette && <CommandPalette entries={entries} recent={recent} close={() => setPalette(false)}
      remember={id => setRecent(old => [id, ...old.filter(x => x !== id)].slice(0, 5))} />}
    {login && <BrainSessionModal close={() => setLogin(false)} connected={() => { bridge.refresh(); reload(); }} />}
    {modal && <dialog aria-label="Environment diagnostics" ref={el => { if (el && !el.open) el.showModal(); }} onClose={() => setModal(false)}>
      <div className="stack"><h2>Environment diagnostics</h2>
        <p>ACE Lab {health.data?.version ?? "—"} · Python {system.data?.python_version ?? "—"}</p>
        <p>Quant Engine (embedded) {bridge.data?.status ?? "—"} · {health.data?.katyusha_status ?? "—"}</p><code>{health.data?.ace_lab_home}</code>
        <div role="alert">{health.error || system.error}</div>
        {adapters.map(([name, info]) => <div className="row line" key={name}><b className="grow">{name}</b>
          <span>{info.available ? "Available" : info.reason}</span></div>)}
        <button onClick={() => setModal(false)}>Close</button>
      </div>
    </dialog>}
  </div></ActivityProvider></SubmissionStatus.Provider>;
}
