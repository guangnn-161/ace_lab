import type { AceDesktopAPI } from "../../../desktop/src/preload";

declare global {
  interface Window { aceDesktop?: AceDesktopAPI }
}
export const studioId = "ace-studio-primary";
export const isDesktop = () => !!window.aceDesktop;

const noop = async () => {};
const unavailable = async () => { throw new Error("Embedded tabs require ACE Lab Desktop."); };
const browser: AceDesktopAPI = {
  sidecar: {
    getStatus: async () => ({
      ready: false, url: location.origin, pid: null, error: "Browser mode",
      katyusha: { ready: false, url: location.origin, pid: null, managed: false, error: "Browser mode" },
    }),
    restart: unavailable,
  },
  webview: {
    open: unavailable, navigate: unavailable, goBack: noop, goForward: noop, reload: noop, stop: noop,
    setZoom: unavailable, findInPage: unavailable, stopFindInPage: noop, toggleDevTools: noop,
    bounds: noop, present: noop, show: noop, hide: noop, hideAll: noop, close: noop, list: async () => [],
    getAgentControl: async () => ({ mode: "locked", last_action: null }),
    setAgentControl: unavailable, onEvent: () => () => {},
  },
  shell: {
    openExternal: async (target: string) => {
      if (!/^https?:\/\//i.test(target)) throw new Error("Unsupported external URL");
      window.open(target, "_blank", "noopener,noreferrer");
    },
  },
  window: { minimize: noop, toggleMaximize: noop, close: noop },
};
export const desktop = window.aceDesktop ?? browser;
