import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from "react";
import { describe } from "../../lib/api";
import { desktop, isDesktop, studioId } from "../../lib/desktop";
import type { AgentControlMode, AgentControlState, WebViewTabInfo } from "../../lib/types";

const home = "https://platform.worldquantbrain.com";
const bookmarks = [
  ["BRAIN Platform", home, "Research and simulate"],
  ["BRAIN Docs", home + "/learn/documentation", "Operators and data"],
  ["arXiv q-fin", "https://arxiv.org/list/q-fin/new", "Latest papers"],
  ["Local Reports", "", "Enter an acefile address"],
] as const;
const web = desktop.webview;
type Props = { active: boolean; modalOpen: boolean; onTab: (id: string | null) => void };
export type WebTabsHandle = { open: (url: string) => Promise<void> };

function address(input: string) {
  const raw = input.trim();
  if (!raw) throw new Error("Enter an address or search term.");
  const explicit = /^(https?|acefile):\/\//i.test(raw);
  if (!explicit && !/^(?:localhost|(?:[\w-]+\.)+[\w-]+|\[[\da-f:]+\])(?::\d+)?(?:[/?#]\S*)?$/i.test(raw)) {
    if (/^[a-z][\w+.-]*:\S/i.test(raw)) throw new Error("Use an HTTP, HTTPS or acefile report address.");
    return "https://duckduckgo.com/?q=" + encodeURIComponent(raw);
  }
  const url = new URL(explicit ? raw : "https://" + raw);
  if (!url.hostname) throw new Error("Missing host name.");
  return url.href;
}

function TabIcon({ src }: { src?: string }) {
  const [failed, setFailed] = useState("");
  return src && failed !== src
    ? <img src={src} alt="" width={15} height={15} referrerPolicy="no-referrer" onError={() => setFailed(src)} />
    : <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden>
      <circle cx="12" cy="12" r="9" /><ellipse cx="12" cy="12" rx="4" ry="9" /><path d="M3 12h18" />
    </svg>;
}

export const WebTabsHost = forwardRef<WebTabsHandle, Props>(function WebTabsHost({ active, modalOpen, onTab }, ref) {
  const viewport = useRef<HTMLDivElement>(null);
  // The main process outlives renderer reloads and host remounts.
  const generation = useRef(Math.floor((performance.timeOrigin + performance.now()) * 1000));
  const scheduleFit = useRef<() => void>();
  const selectedTab = useRef<HTMLDivElement>(null);
  const omnibox = useRef<HTMLInputElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [tabs, setTabs] = useState<WebViewTabInfo[]>([]);
  const currentTabs = useRef(tabs);
  const [id, setId] = useState("");
  const selection = useRef(0);
  const [input, setInput] = useState("");
  const [error, setError] = useState("");
  const [findId, setFindId] = useState("");
  const finding = !!id && findId === id;
  const findRequest = useRef<number>();
  const [query, setQuery] = useState("");
  const [count, setCount] = useState("");
  const [mode, setMode] = useState<AgentControlMode>();
  const [activity, setActivity] = useState<AgentControlState["last_action"]>(null);
  const tab = tabs.find(t => t.id === id);
  const zoom = tab?.zoomFactor ?? 1;
  const report = (err: unknown) => setError(describe(err));

  function hideViews() {
    void web.hideAll(++generation.current).catch(report);
  }

  // Native events can arrive in the same render batch as an open or close.
  function replaceTabs(next: WebViewTabInfo[]) {
    currentTabs.current = next;
    setTabs(next);
  }
  function updateTab(target: string, changes: Partial<WebViewTabInfo>) {
    replaceTabs(currentTabs.current.map(t => t.id === target ? { ...t, ...changes } : t));
  }
  function selectTab(target: string) {
    ++selection.current;
    setId(target);
  }
  function removeTab(target: string) {
    ++selection.current;
    const index = currentTabs.current.findIndex(t => t.id === target);
    const left = currentTabs.current.filter(t => t.id !== target);
    replaceTabs(left);
    setId(old => old === target ? (left[index] ?? left.at(-1))?.id ?? "" : old);
  }
  async function open(raw: string) {
    setError("");
    const url = address(raw);
    if (!isDesktop()) {
      setInput(url);
      throw new Error("Embedded tabs require ACE Lab Desktop.");
    }
    const id = crypto.randomUUID();
    const loading = web.open({ id, url });
    replaceTabs([...currentTabs.current, { id, url, title: "", loading: true, visible: false,
      canGoBack: false, canGoForward: false, zoomFactor: 1 }]);
    selectTab(id);
    try { await loading; }
    catch (err) {
      if (!currentTabs.current.some(t => t.id === id)) return;
      removeTab(id);
      throw err;
    }
  }
  useImperativeHandle(ref, () => ({ open }));

  useEffect(() => {
    if (!isDesktop()) return;
    let disposed = false;
    async function sync(target?: string) {
      const ticket = ++selection.current;
      const list = (await web.list()).filter(t => t.id !== studioId);
      if (disposed) return;
      const existing = currentTabs.current;
      const added = list.filter(t => (!target || t.id === target) && !existing.some(old => old.id === t.id));
      replaceTabs([...existing, ...added]);
      // A pending RPC activation must not undo a newer selection or close.
      if (ticket !== selection.current) return;
      if (target && list.some(t => t.id === target)) setId(target);
      else setId(old => old || added.find(t => t.visible)?.id || added[0]?.id || "");
    }
    void sync().catch(report);
    void web.getAgentControl().then(state => setMode(old => old ?? state.mode)).catch(report);
    const unsubscribe = web.onEvent(e => {
      if (e.id === studioId) return;
      switch (e.type) {
        case "viewport_changed": scheduleFit.current?.(); break;
        case "new_tab":
          // Window opens identify the source. RPC opens identify the new native view.
          if (currentTabs.current.some(t => t.id === e.id)) void open(e.value).catch(report);
          else void sync(e.id).catch(report);
          break;
        case "agent_control": setMode(e.value.mode); break;
        case "agent_activity": setActivity(e.value); break;
        case "nav_state": updateTab(e.id, e.value); break;
        case "zoom": updateTab(e.id, { zoomFactor: e.value }); break;
        case "loading": updateTab(e.id, { loading: e.value }); break;
        case "title": case "url": case "favicon": updateTab(e.id, { [e.type]: e.value }); break;
      }
    });
    return () => { disposed = true; unsubscribe(); };
  }, []);
  useEffect(() => {
    if (!activity) return;
    const timer = window.setTimeout(() => setActivity(null), 6000);
    return () => clearTimeout(timer);
  }, [activity]);
  useEffect(() => { setInput(tab?.url ?? ""); }, [tab?.url, id]);
  useEffect(() => { onTab(id || null); }, [id, onTab]);
  useEffect(() => {
    setFindId("");
    if (active) selectedTab.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [id, active]);
  useEffect(() => {
    if (!finding || !id) return;
    search.current?.focus();
    const unsubscribe = web.onEvent(e => {
      if (e.id === id && e.type === "find_result" && e.value.requestId === findRequest.current)
        setCount(e.value.activeMatchOrdinal + "/" + e.value.matches);
    });
    return () => {
      unsubscribe();
      setQuery("");
      setCount("");
      void web.stopFindInPage({ id }).catch(() => { /* closed tab */ });
    };
  }, [finding, id]);

  useLayoutEffect(() => {
    const node = viewport.current;
    if (!active || modalOpen || !id || id === studioId || !node) {
      hideViews();
      return;
    }
    let frame: number | undefined;
    const containers = [node.closest(".web-host"), node.closest(".workspace"), node.closest("main"), node.closest(".app")];
    const fit = () => {
      frame = undefined;
      if (scheduleFit.current !== schedule) return;
      if (!node.isConnected || !currentTabs.current.some(t => t.id === id)) return hideViews();
      // Native children do not inherit CSS overflow clipping when an ancestor scrolls.
      let { left: x, top: y, right, bottom } = node.getBoundingClientRect();
      for (const container of containers) {
        if (!container) continue;
        const box = container.getBoundingClientRect();
        x = Math.max(x, box.left);
        y = Math.max(y, box.top);
        right = Math.min(right, box.right);
        bottom = Math.min(bottom, box.bottom);
      }
      const width = right - x, height = bottom - y;
      if (width <= 0 || height <= 0) return hideViews();
      void web.present({ id, x, y, width, height, generation: ++generation.current }).catch(report);
    };
    const schedule = () => {
      if (frame === undefined) frame = requestAnimationFrame(fit);
    };
    scheduleFit.current = schedule;
    const observer = new ResizeObserver(schedule);
    for (const target of [node, ...containers]) {
      if (target) observer.observe(target);
    }
    window.addEventListener("resize", schedule);
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("transitionend", schedule, true);
    schedule();
    return () => {
      scheduleFit.current = undefined;
      observer.disconnect();
      window.removeEventListener("resize", schedule);
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("transitionend", schedule, true);
      if (frame !== undefined) cancelAnimationFrame(frame);
      hideViews();
    };
  }, [id, active, modalOpen]);
  // A layout commit can move the viewport without resizing any observed box.
  useLayoutEffect(() => { scheduleFit.current?.(); });

  async function navigate(raw: string) {
    setError("");
    if (!tab) return open(raw);
    await web.navigate({ id, url: address(raw) });
  }
  function close(target: string) {
    hideViews();
    removeTab(target);
    void web.close({ id: target }).catch(report);
  }
  function changeZoom(factor: number) {
    factor = Math.max(.5, Math.min(2.5, Math.round(factor * 10) / 10));
    void web.setZoom({ id, factor }).then(state => updateTab(id, state)).catch(report);
  }
  function find(text: string, forward = true, findNext = false) {
    findRequest.current = undefined;
    if (findNext) setCount("");
    if (!text) return void web.stopFindInPage({ id }).catch(report);
    void web.findInPage({ id, text, forward, findNext }).then(({ requestId }) => {
      findRequest.current = requestId;
    }).catch(report);
  }
  function focusAddress() {
    omnibox.current?.focus();
    omnibox.current?.select();
  }
  function newTab() {
    void open(home).catch(report);
    requestAnimationFrame(focusAddress);
  }
  useEffect(() => {
    if (!active || modalOpen || !isDesktop()) return;
    function shortcut(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || document.activeElement?.closest('dialog, [role="dialog"], [aria-modal="true"]')) return;
      const key = e.key.toLowerCase();
      if (e.ctrlKey && !e.altKey && !e.shiftKey) {
        if (key === "t") newTab();
        else if (key === "l") focusAddress();
        else if (key === "w" && tab) close(id);
        else if (key === "r" && tab) void web.reload({ id }).catch(report);
        else if (key === "f" && tab) {
          setFindId(id);
          search.current?.focus();
          search.current?.select();
        } else return;
      } else if (e.altKey && key === "arrowleft" && tab?.canGoBack) void web.goBack({ id }).catch(report);
      else if (e.altKey && key === "arrowright" && tab?.canGoForward) void web.goForward({ id }).catch(report);
      else if (key === "escape" && finding) setFindId("");
      else return;
      e.preventDefault();
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  });

  function bookmark(url: string) {
    if (url) void open(url).catch(report);
    else { setInput("acefile://"); omnibox.current?.focus(); }
  }
  return <div className="web-host" hidden={!active}>
    <div className="web-tabs row">
      {tabs.map(t => {
        const title = t.title || new URL(t.url).hostname;
        return <div key={t.id} ref={t.id === id ? selectedTab : null} className="web-tab row" data-active={t.id === id}>
          <button className="row" aria-pressed={t.id === id} title={t.url} onClick={() => { selectTab(t.id); setError(""); }}>
            {t.loading ? <i className="web-spinner" /> : <TabIcon src={t.favicon} />}<span>{title}</span>
          </button>
          <button aria-label={"Close " + title} onClick={() => close(t.id)}>×</button>
        </div>;
      })}
      <button disabled={!isDesktop()} onClick={newTab} title="New tab (Ctrl+T)">+ New tab</button>
    </div>
    <div className="web-toolbar row">
      <button title="Back (Alt+Left)" aria-label="Back" disabled={!tab?.canGoBack} onClick={() => web.goBack({ id }).catch(report)}>←</button>
      <button title="Forward (Alt+Right)" aria-label="Forward" disabled={!tab?.canGoForward} onClick={() => web.goForward({ id }).catch(report)}>→</button>
      <button title={tab?.loading ? "Stop" : "Reload (Ctrl+R)"} aria-label={tab?.loading ? "Stop" : "Reload"}
        disabled={!tab} onClick={() => (tab?.loading ? web.stop : web.reload)({ id }).catch(report)}>{tab?.loading ? "×" : "↻"}</button>
      <form className="web-address row" onSubmit={e => { e.preventDefault(); void navigate(input).catch(report); }}>
        <input ref={omnibox} aria-label="Web address or search" placeholder="Search or enter an address" spellCheck={false}
          value={input} onChange={e => setInput(e.target.value)} required />
        <select className="agent-pill" aria-label="Agent control" title="Agent control" disabled={!mode}
          value={mode ?? "locked"} onChange={e => web.setAgentControl({ mode: e.target.value as AgentControlMode })
            .then(state => setMode(state.mode)).catch(report)}>
          <option value="interactive">Interactive</option><option value="read_only">Read-Only</option><option value="locked">Locked</option>
        </select>
      </form>
      <div className="web-zoom row">
        <button aria-label="Zoom out" disabled={!tab || zoom <= .5} onClick={() => changeZoom(zoom - .1)}>−</button>
        <button title="Reset zoom" disabled={!tab} onClick={() => changeZoom(1)}>{Math.round(zoom * 100)}%</button>
        <button aria-label="Zoom in" disabled={!tab || zoom >= 2.5} onClick={() => changeZoom(zoom + .1)}>+</button>
      </div>
      <button title="Find in page (Ctrl+F)" disabled={!tab} aria-pressed={finding} onClick={() => setFindId(finding ? "" : id)}>Find</button>
      <button title="Toggle developer tools" disabled={!tab} onClick={() => web.toggleDevTools({ id }).catch(report)}>DevTools</button>
    </div>
    {finding && tab && <form className="web-find row" onSubmit={e => { e.preventDefault(); find(query); }}>
      <input ref={search} aria-label="Find in page" placeholder="Find in page" value={query}
        onChange={e => { setQuery(e.target.value); find(e.target.value, true, true); }}
        onKeyDown={e => { if (e.key === "Enter" && e.shiftKey) { e.preventDefault(); find(query, false); } }} />
      <span role="status">{query && count}</span>
      <button type="button" disabled={!query} onClick={() => find(query, false)}>Prev</button>
      <button disabled={!query}>Next</button>
      <button type="button" aria-label="Close find" onClick={() => setFindId("")}>×</button>
    </form>}
    <div className="web-bookmarks row">
      {bookmarks.map(([label, url]) => <button key={label} onClick={() => bookmark(url)}>{label}</button>)}
      {activity && <span key={activity.at} className="agent-activity" role="status">Agent: {activity.action} {activity.ref}</span>}
    </div>
    <div role="alert">{error}</div>
    <div className="web-progress" data-loading={tab?.loading} />
    <div className="viewport" ref={viewport}>
      {!isDesktop() ? <div><h2>Desktop view required</h2>
        <p>Open ACE Lab Desktop to use persistent web tabs and local HTML reports.</p>
        {/^https?:\/\//i.test(input) && <a href={input} target="_blank" rel="noopener noreferrer">Open in a browser tab ↗</a>}
      </div> : !tab && <div className="web-home">
        <h2>WebView Lab</h2>
        <div>{bookmarks.map(([label, url, hint]) => <button key={label} onClick={() => bookmark(url)}>
          <TabIcon /><b>{label}</b><span>{hint}</span>
        </button>)}</div>
      </div>}
    </div>
  </div>;
});
