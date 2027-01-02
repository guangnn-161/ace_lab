import { app, BrowserWindow, dialog, ipcMain, nativeImage, protocol, screen, shell, WebContentsView } from "electron";
import { join, resolve } from "node:path";
import { isSafeExternalUrl } from "./external";
import { registerAceFileProtocol } from "./protocol";
import { DualSidecar, isTarget, url } from "./sidecar";
import { clipViewport, partition, WebViewManager, type AgentControlMode, type Presentation } from "./webviews";
import { WebViewRpcServer } from "./webview_rpc";

protocol.registerSchemesAsPrivileged([{
  scheme: "acefile", privileges: { standard: true, secure: true, supportFetchAPI: true },
}]);

const sidecar = new DualSidecar();
let webviewRpc: WebViewRpcServer | undefined;
let quitting = false;
let stopped = false;

function wireWindow(win: BrowserWindow) {
  const views = new WebViewManager(() => {
    const view = new WebContentsView({
      webPreferences: { partition, sandbox: true, contextIsolation: true, nodeIntegration: false },
    });
    view.setVisible(false);
    win.contentView.addChildView(view);
    return {
      webContents: view.webContents,
      setBounds: rect => view.setBounds(rect),
      setVisible: visible => view.setVisible(visible),
      detach: () => win.contentView.removeChildView(view),
    };
  }, event => {
    if (!win.isDestroyed()) win.webContents.send("webview:event", event);
  });

  const lab = resolve(__dirname, "../..");
  const rpc = new WebViewRpcServer(views, process.env.ACE_LAB_HOME || resolve(lab, ".ace-lab"));

  function handle<T>(channel: string, action: (req: T) => unknown) {
    ipcMain.handle(channel, (event, req) => {
      if (event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame ||
          new URL(event.senderFrame.url).origin !== url) throw new Error("Untrusted sender");
      return action(req);
    });
  }
  handle("sidecar:getStatus", () => sidecar.getStatus());
  handle("sidecar:restart", (target: unknown) => {
    if (quitting || (target !== undefined && !isTarget(target))) throw new Error("Invalid restart");
    return sidecar.restart(target);
  });
  handle("webview:open", views.open.bind(views));
  handle("webview:navigate", views.navigate.bind(views));
  handle("webview:goBack", views.goBack.bind(views));
  handle("webview:goForward", views.goForward.bind(views));
  handle("webview:reload", views.reload.bind(views));
  handle("webview:stop", views.stop.bind(views));
  handle("webview:setZoom", views.setZoom.bind(views));
  handle("webview:findInPage", views.findInPage.bind(views));
  handle("webview:stopFindInPage", views.stopFindInPage.bind(views));
  handle("webview:toggleDevTools", views.toggleDevTools.bind(views));
  // Content size and child bounds are already in DIP. Only host page zoom scales CSS pixels.
  const viewportBounds = (rect: Electron.Rectangle) =>
    clipViewport(rect, win.webContents.getZoomFactor(), win.getContentSize());
  handle("webview:bounds", (req: Electron.Rectangle & { id: string }) =>
    views.bounds({ id: req.id, ...viewportBounds(req) }));
  handle("webview:present", (req: Presentation) =>
    views.present({ id: req.id, generation: req.generation, ...viewportBounds(req) }));
  handle("webview:show", views.show.bind(views));
  handle("webview:hide", views.hide.bind(views));
  handle("webview:hideAll", (generation?: number) => views.hideAll(generation));
  handle("webview:close", views.close.bind(views));
  handle("webview:list", () => views.list());
  handle("webview:getAgentControl", () => rpc.getAgentControl());
  handle("webview:setAgentControl", ({ mode }: { mode: AgentControlMode }) => rpc.setAgentControl(mode));
  handle("shell:openExternal", async (target: unknown) => {
    if (!isSafeExternalUrl(target)) throw new Error("Unsupported external URL");
    await shell.openExternal(target);
  });
  handle("window:minimize", () => win.minimize());
  handle("window:toggleMaximize", () => win.isMaximized() ? win.unmaximize() : win.maximize());
  handle("window:close", () => win.close());
  win.webContents.setWindowOpenHandler(({ url: target }) => {
    if (isSafeExternalUrl(target)) void shell.openExternal(target);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", event => event.preventDefault());
  win.webContents.on("will-redirect", event => event.preventDefault());
  win.webContents.on("did-start-navigation", event => {
    if (event.isMainFrame) views.hideAll();
  });
  const invalidate = () => {
    if (!win.isDestroyed()) win.webContents.send("webview:event", { id: "", type: "viewport_changed" });
  };
  const changes = ["resize", "maximize", "unmaximize", "restore", "enter-full-screen", "leave-full-screen", "moved"] as const;
  const windowEvents: NodeJS.EventEmitter = win;
  for (const name of changes) windowEvents.on(name, invalidate);
  screen.on("display-metrics-changed", invalidate);
  win.on("close", () => {
    screen.off("display-metrics-changed", invalidate);
    for (const name of changes) windowEvents.off(name, invalidate);
    for (const tab of views.list()) views.close(tab);
  });
  return rpc;
}

app.setName("ACE Lab");
if (process.platform === "win32") app.setAppUserModelId("com.acelab.desktop");

app.whenReady().then(async () => {
  registerAceFileProtocol(url);
  if (quitting) return;
  const iconPath = resolve(__dirname, "../assets", process.platform === "win32" ? "icon.ico" : "icon.png");
  const appIcon = nativeImage.createFromPath(iconPath);
  const win = new BrowserWindow({
    show: false,
    width: 1480, height: 940, minWidth: 1200, minHeight: 760, frame: false,
    backgroundColor: "#0B141B",
    icon: appIcon.isEmpty() ? iconPath : appIcon,
    title: "ACE Lab — Quant Research OS",
    webPreferences: {
      preload: join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  });
  if (!appIcon.isEmpty()) win.setIcon(appIcon);
  if (process.platform === "win32") {
    win.setAppDetails({
      appId: "com.acelab.desktop",
      appIconPath: iconPath,
      appIconIndex: 0,
      relaunchCommand: `"${process.execPath}" "${resolve(__dirname, "..")}"`,
      relaunchDisplayName: "ACE Lab",
    });
  }
  webviewRpc = wireWindow(win);
  sidecar.setWebViewRpc(await webviewRpc.start());
  if (quitting) return;
  const { ready } = await sidecar.start();
  if (quitting) return;
  if (!ready) throw new Error((await sidecar.getStatus()).error || "Backend unavailable");
  win.setSkipTaskbar(false);
  win.show();
  await win.loadURL(url);
}).catch(error => {
  dialog.showErrorBox("ACE Lab could not start", String(error));
  app.quit();
});

app.on("window-all-closed", () => app.quit());
app.on("before-quit", event => {
  if (stopped) return;
  event.preventDefault();
  if (quitting) return;
  quitting = true;
  void Promise.allSettled([webviewRpc?.stop(), sidecar.stop()]).then(() => {
    stopped = true;
    app.quit();
  });
});
