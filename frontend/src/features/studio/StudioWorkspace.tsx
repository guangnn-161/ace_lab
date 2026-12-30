import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from "react";
import { desktop, isDesktop, studioId as id } from "../../lib/desktop";
import type { BridgeOverview } from "../../lib/types";

const origin = typeof location !== "undefined" ? location.origin : "http://127.0.0.1:8788";
const web = desktop.webview;
const destinations = [
  ["Overview", "/"], ["Data", "/data"], ["Alpha Lab", "/generate"], ["Templates", "/templates"],
  ["Simulate", "/simulate"], ["Evolution", "/evolution"], ["AutoPilot", "/autopilot"],
  ["Memetic", "/memetic"], ["Results", "/results"], ["Guards", "/quality-guards"],
  ["Rescue", "/rescue-tuner"], ["Ops Center", "/ops-center"],
  ["Campaigns", "/ops-center/campaigns"], ["Submission", "/submission-hub"],
] as const;
type Path = typeof destinations[number][1];
export const isStudioPath = (path: unknown): path is Path => destinations.some(([, p]) => p === path);

export function sessionLabel(overview: BridgeOverview | null | undefined) {
  if (overview === undefined) return "Checking";
  if (overview?.status !== "online" || !overview.session) return "Quant Engine unavailable · BRAIN unavailable";
  const session = overview.session;
  const brain = session.ok !== true ? "locked" : session.renew_required ? "expiring soon"
    : "active" + (session.remaining_human ? " · " + session.remaining_human : "");
  return "Quant Engine online · BRAIN " + brain;
}

type Props = {
  active: boolean; modalOpen: boolean; overview: BridgeOverview | null | undefined; refresh: () => void;
};
export type StudioHandle = { jump: (path: Path, current: () => boolean) => Promise<void> };

export const StudioWorkspace = forwardRef<StudioHandle, Props>(function StudioWorkspace(
  { active, modalOpen, overview, refresh }, ref,
) {
  const viewport = useRef<HTMLDivElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const opening = useRef<Promise<void>>();
  const canShow = useRef(false);
  const [ready, setReady] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [path, setPath] = useState<Path>("/");
  const [managed, setManaged] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [error, setError] = useState("");
  const visible = active && !modalOpen;
  const unavailable = () => setError("Cannot reach Quant Engine. Try Reload.");

  function updatePath(url: string) {
    const location = new URL(url);
    if (location.origin === origin && isStudioPath(location.pathname)) setPath(location.pathname);
  }

  function ensureView() {
    // Both the first command and activation can arrive while the list is in flight.
    return opening.current ??= web.list().then(async tabs => {
      const existing = tabs.find(tab => tab.id === id);
      const view = existing ?? await web.open({ id, url: origin + "/" });
      updatePath(view.url);
      setReady(true);
      setError("");
    }).catch(e => {
      opening.current = undefined;
      unavailable();
      throw e;
    });
  }

  useEffect(() => {
    if (!active) return;
    if (isDesktop()) void ensureView().catch(() => {});
    else setReady(true);
  }, [active]);

  useEffect(() => {
    if (!isDesktop()) return;
    return web.onEvent(event => {
      if (event.id === id && event.type === "url") updatePath(String(event.value));
    });
  }, []);

  useEffect(() => {
    if (!active || !isDesktop() || restarting) return;
    let current = true;
    void desktop.sidecar.getStatus().then(status => {
      if (current) setManaged(status.katyusha.managed);
    }, () => { if (current) setManaged(false); });
    return () => { current = false; };
  }, [active, restarting, overview]);

  useLayoutEffect(() => {
    const node = viewport.current;
    if (!node) return;
    if (!isDesktop()) {
      if (!visible) return;
      const measureFrame = () => {
        const { width, height } = node.getBoundingClientRect();
        setCollapsed(!node.isConnected || width <= 0 || height <= 0);
      };
      const observer = new ResizeObserver(measureFrame);
      observer.observe(node);
      measureFrame();
      return () => observer.disconnect();
    }
    const hide = () => { void web.hide({ id }).catch(() => {}); };
    if (!visible || !ready) {
      if (opening.current) hide();
      return;
    }
    let disposed = false, sequence = 0;
    const measure = () => {
      const box = node.getBoundingClientRect();
      const x = Math.round(box.x), y = Math.round(box.y);
      const width = Math.round(box.x + box.width) - x, height = Math.round(box.y + box.height) - y;
      return node.isConnected && width > 0 && height > 0 ? { id, x, y, width, height } : null;
    };
    const fit = async () => {
      if (disposed) return;
      const ticket = ++sequence;
      const bounds = measure();
      canShow.current = !!bounds;
      if (!bounds) return hide();
      await web.bounds(bounds);
      if (disposed || ticket !== sequence) return;
      if (!measure()) { canShow.current = false; return hide(); }
      await web.show({ id });
      if (!canShow.current || !measure()) hide();
    };
    const resize = () => { void fit().catch(() => { if (!disposed) unavailable(); }); };
    const observer = new ResizeObserver(resize);
    observer.observe(node);
    window.addEventListener("resize", resize);
    window.addEventListener("scroll", resize, true);
    resize();
    return () => {
      disposed = true;
      canShow.current = false;
      observer.disconnect();
      window.removeEventListener("resize", resize);
      window.removeEventListener("scroll", resize, true);
      hide();
    };
  }, [visible, ready, error]);

  async function jump(next: Path, current = () => true) {
    if (!isStudioPath(next) || !current()) throw new Error("Invalid Studio command");
    if (isDesktop()) {
      await ensureView();
      if (!current()) throw new Error("Project changed");
      await web.navigate({ id, url: origin + next });
      if (!current()) throw new Error("Project changed");
    } else if (frame.current && next === path) {
      frame.current.src = origin + next;
    }
    setPath(next);
    setError("");
  }
  useImperativeHandle(ref, () => ({ jump }));

  async function reload() {
    refresh();
    if (isDesktop() && !ready) return ensureView();
    await jump(path);
  }

  async function restart() {
    if (!managed || restarting) return;
    setRestarting(true);
    try {
      const status = await desktop.sidecar.restart("katyusha");
      setManaged(status.katyusha.managed);
      if (!status.katyusha.ready) { refresh(); unavailable(); return; }
      await reload();
    } catch { unavailable(); }
    finally { setRestarting(false); }
  }

  return <section className="studio grow" hidden={!active} aria-label="ACE Studio">
    <div className="studio-controls row wrap">
      <span className="session grow" role="status">{sessionLabel(overview)}</span>
      <button onClick={() => void reload().catch(unavailable)}>Reload</button>
      {isDesktop() && <button disabled={!managed || restarting} onClick={restart}>
        {restarting ? "Restarting…" : "Restart Engine"}
      </button>}
    </div>
    <div className="studio-jumps row" role="group" aria-label="Studio destinations"
      onKeyDown={event => {
        const buttons = Array.from(event.currentTarget.querySelectorAll("button"));
        const at = buttons.indexOf(event.target as HTMLButtonElement);
        const next = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: buttons.length - 1 };
        if (Object.hasOwn(next, event.key)) {
          event.preventDefault();
          buttons[(next[event.key as keyof typeof next] + buttons.length) % buttons.length].focus();
        }
      }}>
      {destinations.map(([label, target]) => <button key={target}
        aria-current={path === target ? "page" : undefined}
        onClick={() => void jump(target).catch(unavailable)}>{label}</button>)}
    </div>
    {(error || overview === null || overview?.status === "offline") &&
      <div role="alert">{error || "Quant Engine unavailable. Choose Reload."}</div>}
    <div ref={viewport} className="studio-viewport">
      {!isDesktop() && ready && <iframe ref={frame} title="ACE Studio" src={origin + path}
        hidden={!visible || collapsed} tabIndex={visible && !collapsed ? 0 : -1}
        sandbox="allow-scripts allow-forms allow-same-origin"
        onError={unavailable} />}
    </div>
  </section>;
});
