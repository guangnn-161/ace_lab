import { contextBridge, ipcRenderer } from "electron";
import type { DualStatus, RestartTarget } from "./sidecar";
import type { AgentControlMode, AgentControlState, Presentation, ViewEvent, WebViewTabInfo } from "./webviews";

type Target = { id: string };
type Navigate = Target & { url: string };
const invoke = <T = void>(channel: string, request?: unknown): Promise<T> =>
  ipcRenderer.invoke(channel, request);

const api = {
  sidecar: {
    getStatus: () => invoke<DualStatus>("sidecar:getStatus"),
    restart: (target?: RestartTarget) => invoke<DualStatus>("sidecar:restart", target),
  },
  webview: {
    open: (req: Navigate & { partition?: string }) => invoke<Navigate>("webview:open", req),
    navigate: (req: Navigate) => invoke<Navigate>("webview:navigate", req),
    goBack: (req: Target) => invoke("webview:goBack", req),
    goForward: (req: Target) => invoke("webview:goForward", req),
    reload: (req: Target) => invoke("webview:reload", req),
    stop: (req: Target) => invoke("webview:stop", req),
    setZoom: (req: Target & { factor: number }) => invoke<{ zoomFactor: number }>("webview:setZoom", req),
    findInPage: (req: Target & { text: string } & Electron.FindInPageOptions) =>
      invoke<{ requestId: number }>("webview:findInPage", req),
    stopFindInPage: (req: Target) => invoke("webview:stopFindInPage", req),
    toggleDevTools: (req: Target) => invoke("webview:toggleDevTools", req),
    bounds: (req: Target & Electron.Rectangle) => invoke("webview:bounds", req),
    present: (req: Presentation) => invoke("webview:present", req),
    show: (req: Target) => invoke("webview:show", req),
    hide: (req: Target) => invoke("webview:hide", req),
    hideAll: (generation?: number) => invoke("webview:hideAll", generation),
    close: (req: Target) => invoke("webview:close", req),
    list: () => invoke<WebViewTabInfo[]>("webview:list"),
    getAgentControl: () => invoke<AgentControlState>("webview:getAgentControl"),
    setAgentControl: (req: { mode: AgentControlMode }) => invoke<AgentControlState>("webview:setAgentControl", req),
    onEvent(cb: (evt: ViewEvent) => void) {
      const listener = (_event: Electron.IpcRendererEvent, data: ViewEvent) => cb(data);
      ipcRenderer.on("webview:event", listener);
      return () => { ipcRenderer.removeListener("webview:event", listener); };
    },
  },
  shell: {
    openExternal: (target: string) => invoke("shell:openExternal", target),
  },
  window: {
    minimize: () => invoke("window:minimize"),
    toggleMaximize: () => invoke("window:toggleMaximize"),
    close: () => invoke("window:close"),
  },
};

export type AceDesktopAPI = typeof api;
contextBridge.exposeInMainWorld("aceDesktop", api);
