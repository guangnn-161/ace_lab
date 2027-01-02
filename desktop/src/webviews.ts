import type { EventEmitter } from "node:events";
import type { Rectangle, WebContents } from "electron";

export const partition = "persist:ace-lab-web";
type Target = { id: string };
export type Presentation = Target & Rectangle & { generation: number };
type Navigation = Target & { url: string };
export type AgentControlMode = "interactive" | "read_only" | "locked";
export type AgentControlState = {
  mode: AgentControlMode;
  last_action: { action: string; ref: string | null; tab_id: string; at: string } | null;
};
type Activity = NonNullable<AgentControlState["last_action"]>;
type NavState = { canGoBack: boolean; canGoForward: boolean };
export type WebViewTabInfo = Navigation & NavState & {
  title: string; favicon?: string; visible: boolean; loading: boolean; zoomFactor: number;
};
export type ViewEvent = Target & (
  | { type: "viewport_changed" }
  | { type: "url" | "title" | "favicon" | "new_tab"; value: string }
  | { type: "focus" | "loading"; value: boolean }
  | { type: "nav_state"; value: NavState }
  | { type: "zoom"; value: number }
  | { type: "find_result"; value: Electron.Result }
  | { type: "agent_activity"; value: Activity }
  | { type: "agent_control"; value: AgentControlState }
);
type History = Partial<Pick<WebContents["navigationHistory"],
  "canGoBack" | "canGoForward" | "goBack" | "goForward" | "getActiveIndex" | "getEntryAtIndex">>;
interface NativeView {
  webContents: Pick<WebContents, "loadURL" | "close" | "setWindowOpenHandler"> &
    Pick<EventEmitter, "on"> & { navigationHistory?: History } & Partial<Pick<WebContents,
      "reload" | "stop" | "setZoomFactor" | "getZoomFactor" | "findInPage" | "stopFindInPage" |
      "openDevTools" | "closeDevTools" | "isDevToolsOpened" | "capturePage" | "executeJavaScript" |
      "executeJavaScriptInIsolatedWorld" | "sendInputEvent">>;
  setBounds(rect: Rectangle): void;
  setVisible(visible: boolean): void;
  detach(): void;
}
type Tab = WebViewTabInfo & { view: NativeView; measured: boolean };

export function clipViewport({ x, y, width, height }: Rectangle, zoom: number, [w, h]: number[]): Rectangle {
  if (![x, y, width, height, zoom].every(Number.isFinite) || zoom <= 0 || width <= 0 || height <= 0)
    return { x: 0, y: 0, width: 0, height: 0 };
  const edge = (value: number, limit: number) => Math.max(0, Math.min(limit, Math.round(value * zoom)));
  const left = edge(x, w), top = edge(y, h);
  return { x: left, y: top, width: edge(x + width, w) - left, height: edge(y + height, h) - top };
}

export function allowed(id: string, url: string) {
  try {
    const target = new URL(url);
    if (id === "ace-studio-primary")
      return target.protocol === "http:" && target.origin === "http://127.0.0.1:8788"
        && !target.username && !target.password;
    return ["https:", "http:", "acefile:"].includes(target.protocol) && !!target.hostname;
  } catch { return false; }
}

function canTravel(id: string, history: History | undefined, offset: -1 | 1) {
  if (!history || !(offset === -1 ? history.canGoBack?.() : history.canGoForward?.())) return false;
  if (!history.getActiveIndex || !history.getEntryAtIndex) return id !== "ace-studio-primary";
  const entry = history.getEntryAtIndex(history.getActiveIndex() + offset);
  return !!entry && allowed(id, entry.url);
}

export class WebViewManager {
  private tabs = new Map<string, Tab>();
  private presentationGen = 0;

  constructor(
    private viewFactory: () => NativeView,
    private emit: (event: ViewEvent) => void,
  ) {}

  private get(id: string) {
    const tab = this.tabs.get(id);
    if (!tab) throw new Error("Unknown tab");
    return tab;
  }

  async open({ id, url }: Navigation & { partition?: string }) {
    if (!id || this.tabs.has(id) || !allowed(id, url)) throw new Error("Invalid tab or URL");
    const view = this.viewFactory();
    view.setVisible(false);
    const tab: Tab = { id, url, title: "", favicon: undefined, visible: false, loading: false,
      canGoBack: false, canGoForward: false, zoomFactor: 1, view,
      measured: false };
    // Background captures need a viewport before WebTabsHost first measures the tab.
    view.setBounds({ x: 0, y: 0, width: 1280, height: 720 });
    this.tabs.set(id, tab);
    const contents = view.webContents;
    const update = (event: ViewEvent) => {
      if (this.tabs.get(id) === tab) this.emit(event);
    };
    contents.setWindowOpenHandler(({ url }) => {
      if (allowed(id, url)) update({ id, type: "new_tab", value: url });
      return { action: "deny" };
    });
    const guard = (event: Electron.Event & { url: string }) => {
      if (!allowed(id, event.url)) event.preventDefault();
    };
    for (const name of ["will-navigate", "will-frame-navigate", "will-redirect"]) {
      contents.on(name, guard);
    }
    const navState = () => {
      const history = contents.navigationHistory;
      tab.canGoBack = canTravel(id, history, -1);
      tab.canGoForward = canTravel(id, history, 1);
      update({ id, type: "nav_state", value: { canGoBack: tab.canGoBack, canGoForward: tab.canGoForward } });
    };
    const location = (_: unknown, next: string, main = true) => {
      if (!main) return;
      update({ id, type: "url", value: tab.url = next });
      navState();
    };
    contents.on("did-navigate", (_event, next) => location(_event, next));
    contents.on("did-navigate-in-page", location);
    contents.on("page-title-updated", (_, title: string) => update({ id, type: "title", value: tab.title = title }));
    contents.on("focus", () => update({ id, type: "focus", value: true }));
    contents.on("did-start-loading", () => update({ id, type: "loading", value: tab.loading = true }));
    contents.on("did-stop-loading", () => {
      update({ id, type: "loading", value: tab.loading = false });
      navState();
    });
    contents.on("page-favicon-updated", (_, icons: string[]) => {
      const icon = icons.find(value => /^data:image\//i.test(value) ||
        (/^https?:/i.test(value) && URL.canParse(value)));
      if (icon) update({ id, type: "favicon", value: tab.favicon = icon });
    });
    contents.on("found-in-page", (_, value: Electron.Result) => update({ id, type: "find_result", value }));
    try {
      await contents.loadURL(url);
      return { id, url: tab.url };
    } catch (error) {
      if (this.tabs.get(id) === tab) this.close({ id });
      throw error;
    }
  }

  async navigate({ id, url }: Navigation) {
    if (!allowed(id, url)) throw new Error("Unsupported URL");
    const tab = this.get(id);
    const contents = tab.view.webContents;
    const history = contents.navigationHistory;
    if (history?.canGoBack?.() && history.goBack && history.getActiveIndex &&
        history.getEntryAtIndex?.(history.getActiveIndex() - 1)?.url === url) {
      history.goBack();
    } else {
      await contents.loadURL(url);
    }
    return { id, url };
  }

  getWebContents(id: string) { return this.get(id).view.webContents; }

  goBack({ id }: Target) {
    const history = this.getWebContents(id).navigationHistory;
    if (canTravel(id, history, -1)) history?.goBack?.();
  }

  goForward({ id }: Target) {
    const history = this.getWebContents(id).navigationHistory;
    if (canTravel(id, history, 1)) history?.goForward?.();
  }

  reload({ id }: Target) { this.getWebContents(id).reload?.(); }
  stop({ id }: Target) { this.getWebContents(id).stop?.(); }

  setZoom({ id, factor }: Target & { factor: number }) {
    if (!Number.isFinite(factor)) throw new Error("Invalid zoom factor");
    const tab = this.get(id);
    const zoomFactor = Math.max(0.5, Math.min(2.5, factor));
    tab.view.webContents.setZoomFactor?.(zoomFactor);
    tab.zoomFactor = zoomFactor;
    this.emit({ id, type: "zoom", value: zoomFactor });
    return { zoomFactor };
  }

  findInPage({ id, text, ...options }: Target & { text: string } & Electron.FindInPageOptions) {
    return { requestId: this.getWebContents(id).findInPage?.(text, options) ?? 0 };
  }

  stopFindInPage({ id }: Target) { this.getWebContents(id).stopFindInPage?.("clearSelection"); }

  toggleDevTools({ id }: Target) {
    const contents = this.getWebContents(id);
    if (contents.isDevToolsOpened?.()) contents.closeDevTools?.();
    else contents.openDevTools?.();
  }

  emitAgentActivity(id: string, info: Activity) { this.emit({ id, type: "agent_activity", value: info }); }
  emitAgentControl(state: AgentControlState) { this.emit({ id: "", type: "agent_control", value: state }); }
  emitNewTab(id: string) { this.emit({ id, type: "new_tab", value: this.get(id).url }); }

  bounds({ id, x, y, width, height }: Target & Rectangle) {
    const tab = this.get(id);
    if (![x, y, width, height].every(Number.isSafeInteger) || x < 0 || y < 0 || width <= 0 || height <= 0) {
      tab.measured = false;
      this.hide(tab);
      return;
    }
    tab.view.setBounds({ x, y, width, height });
    tab.measured = true;
  }

  present({ id, generation, ...rect }: Presentation) {
    const tab = this.tabs.get(id);
    if (!tab || !Number.isSafeInteger(generation) || generation <= this.presentationGen) return;
    this.presentationGen = generation;
    this.bounds({ id, ...rect });
    if (tab.measured) this.show(tab);
    else this.hideVisible();
  }

  private hideVisible() {
    for (const tab of this.tabs.values()) if (tab.visible) this.hide(tab);
  }

  show({ id }: Target) {
    const tab = this.get(id);
    if (!tab.measured || tab.visible) return;
    this.hideVisible();
    tab.view.setVisible(true);
    tab.visible = true;
  }

  hide({ id }: Target) {
    const tab = this.get(id);
    tab.view.setVisible(false);
    tab.visible = false;
  }

  hideAll(generation = this.presentationGen + 1) {
    if (!Number.isSafeInteger(generation) || generation <= this.presentationGen) return;
    this.presentationGen = generation;
    this.hideVisible();
  }

  close({ id }: Target) {
    const tab = this.get(id);
    if (tab.visible) this.hide(tab);
    const { view } = tab;
    this.tabs.delete(id);
    view.detach();
    view.webContents.close();
  }

  list(): WebViewTabInfo[] {
    return Array.from(this.tabs.values(), ({ view, measured, ...info }) => info);
  }
}
