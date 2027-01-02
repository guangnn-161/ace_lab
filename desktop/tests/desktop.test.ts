import assert from "node:assert/strict";
import type { ChildProcess } from "node:child_process";
import { EventEmitter } from "node:events";
import { mkdirSync, mkdtempSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import fs from "node:fs/promises";
import { PassThrough } from "node:stream";
import { runInNewContext } from "node:vm";
import test from "node:test";
import { isSafeExternalUrl } from "../src/external";
import { getMimeType, resolveAceFilePath } from "../src/protocol";
import { DualSidecar, katyushaUrl, Sidecar, url } from "../src/sidecar";
import { clipViewport, WebViewManager, type ViewEvent } from "../src/webviews";
import { isBlockedOrigin, isSubmitRisk, sanitizeInspectScript, WebViewRpcServer } from "../src/webview_rpc";

test("desktop icons and Windows taskbar integration are built", async () => {
  const desktop = join(__dirname, "../..");
  const [ico, png, main] = await Promise.all([
    fs.readFile(join(desktop, "assets", "icon.ico")),
    fs.readFile(join(desktop, "assets", "icon.png")),
    fs.readFile(join(desktop, "dist", "main.js"), "utf8"),
  ]);
  assert.deepEqual(ico.subarray(0, 4), Buffer.from("00000100", "hex"));
  const entries = ico.readUInt16LE(4);
  assert.ok(entries >= 4 && ico.length >= 6 + 16 * entries);
  assert.deepEqual(png.subarray(0, 8), Buffer.from("89504e470d0a1a0a", "hex"));
  assert.match(main, /setAppUserModelId/);
  assert.match(main, /icon\.ico/);
});

class FakeContents extends EventEmitter {
  loads: string[] = [];
  destroyed = false;
  async loadURL(url: string) { this.loads.push(url); }
  close() { this.destroyed = true; }
  popup!: Parameters<Electron.WebContents["setWindowOpenHandler"]>[0];
  setWindowOpenHandler(handler: typeof this.popup) { this.popup = handler; }
  calls: unknown[] = [];
  navigationHistory = {
    canGoBack: () => true, canGoForward: () => true,
    goBack: () => { this.calls.push("back"); },
    goForward: () => { this.calls.push("forward"); },
  };
  reload() { this.calls.push("reload"); }
  stop() { this.calls.push("stop"); }
  setZoomFactor(n: number) { this.calls.push(n); }
  findInPage(text: string, options?: Electron.FindInPageOptions) {
    this.calls.push([text, options]);
    return 7;
  }
  stopFindInPage(action: string) { this.calls.push(action); }
  tools = false;
  isDevToolsOpened() { return this.tools; }
  openDevTools() { this.tools = true; }
  closeDevTools() { this.tools = false; }
  page: object = {};
  async executeJavaScript(code: string) { return runInNewContext(code, this.page); }
  async capturePage() {
    return { toPNG: () => Buffer.from("png"), getSize: () => ({ width: 800, height: 600 }) } as Electron.NativeImage;
  }
}

test("an existing backend stays unowned across start and stop", async t => {
  const probe = t.mock.method(globalThis, "fetch", async (input: string) => {
    assert.equal(input, url + "/api/v1/healthz");
    return Response.json({ ok: true });
  });
  const sidecar = new Sidecar();
  assert.deepEqual(await sidecar.start(), { ready: true, url });
  assert.equal((await sidecar.getStatus()).pid, null);
  await sidecar.stop();
  assert.equal((await sidecar.getStatus()).ready, true);
  assert.equal(probe.mock.callCount(), 3);
});

function harness(createContents = () => new FakeContents()) {
  const views: FakeContents[] = [];
  const events: ViewEvent[] = [];
  const rectangles: Electron.Rectangle[] = [];
  const visible = new Set<FakeContents>();
  const manager = new WebViewManager(() => {
    const webContents = createContents();
    views.push(webContents);
    return {
      webContents,
      setVisible(show: boolean) { if (show) visible.add(webContents); else visible.delete(webContents); },
      setBounds(bounds: Electron.Rectangle) { rectangles.push(bounds); },
      detach() { visible.delete(webContents); },
    };
  }, event => events.push(event));
  return { manager, views, visible, events, rectangles };
}

const viewport = { x: 201, y: 125, width: 701, height: 512 };

test("hidden capture bounds never authorize show before measurement", async () => {
  const { manager, visible, rectangles } = harness();
  const id = "background";
  await manager.open({ id, url: "https://example.org/" });
  manager.show({ id });
  assert.equal(visible.size, 0);
  assert.equal(manager.list()[0].visible, false);
  assert.deepEqual(rectangles, [{ x: 0, y: 0, width: 1280, height: 720 }]);
});

test("host zoom rounds outer edges once and clips to content DIP", () => {
  const rect = { x: 13.3, y: 24.4, width: 100.5, height: 101.5 };
  assert.deepEqual(clipViewport(rect, 1.25, [500, 400]), { x: 17, y: 31, width: 125, height: 126 });
  assert.deepEqual(clipViewport({ ...rect, x: -2, y: -3 }, 1.5, [140, 148]),
    { x: 0, y: 0, width: 140, height: 148 });
  assert.equal(clipViewport(viewport, 1, [200, 500]).width, 0);
  assert.equal(clipViewport(viewport, 1, [900, 125]).height, 0);
  assert.equal(clipViewport({ ...rect, width: NaN }, 1, [900, 500]).width, 0);
});

test("atomic presentation rejects stale switches and modal or route races", async () => {
  const { manager, visible, views, rectangles } = harness();
  for (const id of ["a", "b"]) await manager.open({ id, url: "https://example.org/" });
  const present = (id: string, generation: number) => manager.present({ id, generation, ...viewport });
  present("a", 1);
  assert.deepEqual(rectangles.at(-1), viewport);
  manager.show({ id: "b" });
  assert.deepEqual([...visible], [views[0]]);
  present("b", 3);
  present("a", 2);
  present("a", 3);
  manager.hideAll(2);
  assert.deepEqual([...visible], [views[1]]);
  manager.hideAll(5);
  present("a", 4);
  assert.equal(visible.size, 0);
  for (let generation = 6; generation < 36; generation++) {
    present(generation % 2 ? "b" : "a", generation);
    assert.deepEqual([...visible], [views[generation % 2]]);
  }
  manager.hideAll();
  assert.equal(visible.size, 0);
  manager.close({ id: "b" });
  present("b", 37);
  assert.equal(visible.size, 0);
});

test("invalid and fully clipped presentations invalidate previous measurements", async () => {
  const { manager, visible } = harness();
  const id = "one";
  await manager.open({ id, url: "https://example.org/" });
  let generation = 0;
  for (const rect of [{ width: 0 }, { height: -1 }, { x: NaN }, clipViewport(viewport, 1, [100, 200])]) {
    manager.present({ id, ...viewport, generation: ++generation });
    assert.equal(visible.size, 1);
    manager.present({ id, ...viewport, ...rect, generation: ++generation });
    manager.show({ id });
    assert.equal(visible.size, 0);
  }
});

test("closing a still-loading tab ignores late events and presentation", async () => {
  let rejectLoad!: (reason: Error) => void;
  const contents = new FakeContents();
  contents.loadURL = () => new Promise<void>((_, reject) => { rejectLoad = reject; });
  const { manager, visible, events } = harness(() => contents);
  const id = "pending";
  const loading = manager.open({ id, url: "https://example.org/" });
  contents.emit("did-start-loading");
  manager.present({ id, ...viewport, generation: 1 });
  manager.close({ id });
  contents.emit("did-stop-loading");
  rejectLoad(new Error("aborted"));
  await assert.rejects(loading, /aborted/);
  manager.present({ id, ...viewport, generation: 2 });
  assert.equal(contents.destroyed, true);
  assert.equal(visible.size, 0);
  assert.deepEqual(manager.list(), []);
  assert.deepEqual(events, [{ id, type: "loading", value: true }]);
});

test("SC-006 • five live tabs keep their original document across switches", async () => {
  const { manager, views, visible } = harness();
  const urls = Array.from({ length: 5 }, (_, i) =>
    i % 2 ? "acefile://project/work/" + i + ".html" : "https://example.org/" + i);
  await Promise.all(urls.map((url, i) => manager.open({ id: String(i), url })));
  urls.forEach((_, i) => manager.bounds({ id: String(i), ...viewport }));
  for (let round = 0; round < 5; round++) {
    for (let i = 0; i < urls.length; i++) {
      manager.show({ id: String(i) });
      assert.deepEqual([...visible], [views[i]]);
      assert.equal(manager.list().filter(tab => tab.visible).length, 1);
    }
  }
  assert.equal(manager.list().length, 5);
  assert.equal(views.length, 5);
  views.forEach((view, i) => {
    assert.deepEqual(view.loads, [urls[i]]);
    assert.equal(view.destroyed, false);
  });
});

test("modal, bounds, telemetry, navigation guard and explicit close", async () => {
  const { manager, views, visible, events, rectangles } = harness();
  const id = "one";
  await manager.open({ id, url: "https://example.org/" });
  assert.deepEqual(rectangles.at(-1), { x: 0, y: 0, width: 1280, height: 720 });
  assert.equal(visible.size, 0);
  assert.equal(manager.list()[0].visible, false);
  const rect = { x: 201, y: 125, width: 701, height: 512 };
  manager.bounds({ id, ...rect });
  manager.show({ id });
  assert.deepEqual(rectangles.at(-1), rect);
  manager.hideAll();
  assert.equal(visible.size, 0);
  assert.equal(views[0].destroyed, false);
  views[0].emit("page-title-updated", {}, "Research");
  views[0].emit("did-navigate", {}, "https://example.org/report");
  views[0].emit("did-start-loading");
  views[0].emit("focus");
  assert.deepEqual(events.map(e => e.type), ["title", "url", "nav_state", "loading", "focus"]);
  assert.equal(manager.list()[0].title, "Research");
  for (const url of ["file:///private.txt", "shell:open", "javascript:alert(1)"]) {
    await assert.rejects(manager.navigate({ id, url }));
    let blocked = false;
    views[0].emit("will-redirect", { url, preventDefault() { blocked = true; } });
    assert.ok(blocked);
  }
  manager.close({ id });
  assert.equal(views[0].destroyed, true);
  assert.deepEqual(manager.list(), []);
});

test("browser controls, navigation state, find results and managed popups", async () => {
  const { manager, views, events } = harness();
  const id = "web", url = "https://example.org/";
  await manager.open({ id, url });
  const [view] = views;
  assert.equal(manager.getWebContents(id), view);
  assert.throws(() => manager.getWebContents("missing"));
  assert.equal(manager.list()[0].zoomFactor, 1);
  manager.goBack({ id });
  manager.goForward({ id });
  manager.reload({ id });
  manager.stop({ id });
  for (const [factor, zoomFactor] of [[0, 0.5], [1.25, 1.25], [3, 2.5]]) {
    assert.deepEqual(manager.setZoom({ id, factor }), { zoomFactor });
  }
  const options = { forward: false, matchCase: true, findNext: true };
  assert.deepEqual(manager.findInPage({ id, text: "ACE", ...options }), { requestId: 7 });
  view.emit("found-in-page", {}, { requestId: 7, matches: 3 });
  assert.deepEqual(events.at(-1), { id, type: "find_result", value: { requestId: 7, matches: 3 } });
  manager.stopFindInPage({ id });
  assert.deepEqual(view.calls, ["back", "forward", "reload", "stop", 0.5, 1.25, 2.5,
    ["ACE", options], "clearSelection"]);
  manager.toggleDevTools({ id });
  assert.ok(view.tools);
  manager.toggleDevTools({ id });
  assert.ok(!view.tools);
  view.emit("did-start-loading");
  assert.ok(manager.list()[0].loading);
  view.emit("did-navigate", {}, url, 200);
  view.emit("did-navigate-in-page", {}, url + "#a", true);
  view.emit("did-stop-loading");
  assert.equal(events.filter(e => e.type === "nav_state").length, 3);
  view.emit("page-favicon-updated", {}, ["javascript:bad", "data:text/html,bad"]);
  assert.ok(!manager.list()[0].favicon);
  for (const icon of ["http://example.org/icon", url + "icon", "data:image/png;base64,AA=="]) {
    view.emit("page-favicon-updated", {}, [icon]);
    assert.deepEqual(events.at(-1), { id, type: "favicon", value: icon });
  }
  assert.deepEqual(manager.list(), [{ id, url: url + "#a", title: "", visible: false,
    favicon: "data:image/png;base64,AA==", loading: false, canGoBack: true, canGoForward: true, zoomFactor: 2.5 }]);
  for (const next of ["javascript:bad", "file:///x", "data:text/html,x", url]) {
    assert.deepEqual(view.popup({ url: next } as Electron.HandlerDetails), { action: "deny" });
  }
  assert.deepEqual(events.filter(e => e.type === "new_tab"), [{ id, type: "new_tab", value: url }]);
});

test("acefile confines real files to the workspace, including junctions", () => {
  const root = mkdtempSync(join(__dirname, "acefile-"));
  const workspace = join(root, "workspace");
  mkdirSync(join(workspace, "work"), { recursive: true });
  const report = join(workspace, "work", "report.html");
  writeFileSync(report, "<h1>Report</h1>");
  writeFileSync(join(root, "secret.txt"), "outside");
  mkdirSync(join(root, "outside"));
  writeFileSync(join(root, "outside", "secret.txt"), "outside");
  symlinkSync(join(root, "outside"), join(workspace, "link"), process.platform === "win32" ? "junction" : "dir");
  assert.equal(resolveAceFilePath(workspace, "work/report.html"), realpathSync(report));
  assert.equal(getMimeType(report), "text/html");
  assert.equal(getMimeType("app.JS"), "application/javascript");
  for (const path of ["../secret.txt", "work/../work/report.html", "%2e%2e/secret.txt",
    "C:\\Windows\\System32\\drivers\\etc\\hosts", "\\\\server\\share", "a.txt:stream",
    "link/secret.txt", "work/%00", "/absolute", "..%5csecret.txt"]) {
    assert.throws(() => resolveAceFilePath(workspace, path),
      path.startsWith("link/") ? /escapes project/ : /Unsafe report path/, path);
  }
});

function supervisor(env: NodeJS.ProcessEnv = {}, failLab = false) {
  const launches: NodeJS.ProcessEnv[] = [];
  const argsLog: string[][] = [];
  const live = new Set<string>();
  const children: (EventEmitter & { stderr: PassThrough })[] = [];
  const killed: number[] = [];
  let now = 0;
  const runtime = {
    env, now: () => now, wait: async (ms: number) => { now += ms; },
    probe: async (origin: string) => live.has(origin),
    launch(args: string[], cwd: string, childEnv: NodeJS.ProcessEnv) {
      argsLog.push(args);
      launches.push(childEnv);
      assert.ok(!args.includes("8766"), "Must never spawn legacy Katyusha :8766");
      assert.ok(!cwd.includes("Katyusha-Order"), "Must never launch from Katyusha-Order");
      assert.ok(args.includes("ace_lab") && args.includes("8788") && cwd.endsWith("backend"));
      assert.ok(!childEnv.KATYUSHA_MCP_CALLERS);
      assert.equal(childEnv.ACE_LAB_KATYUSHA_URL, undefined);
      assert.equal(childEnv.ACE_LAB_KATYUSHA_TOKEN, undefined);
      const pid = 100 + children.length;
      const events = Object.assign(new EventEmitter(), { stderr: new PassThrough() });
      children.push(events);
      if (!failLab) live.add(url);
      return Object.assign(events, { pid, exitCode: null, signalCode: null, kill() {
        live.delete(url);
        killed.push(pid);
        events.emit("close");
        return true;
      } }) as unknown as ChildProcess;
    },
  };
  const pair = new DualSidecar(runtime);
  return { pair, runtime, launches, argsLog, children, killed, live };
}

test("only the Lab backend receives the live WebView RPC credentials", async () => {
  const h = supervisor({
    ACE_LAB_WEBVIEW_RPC_TOKEN: "stale", ACE_LAB_WEBVIEW_RPC_URL: "stale",
    ACE_LAB_KATYUSHA_URL: "http://127.0.0.1:8766", ACE_LAB_KATYUSHA_TOKEN: "stale",
  });
  const info = { url: "http://127.0.0.1:12345", token: "private-rpc-token" };
  h.pair.setWebViewRpc(info);
  const status = await h.pair.start();
  assert.equal(h.launches.length, 1);
  const [lab] = h.launches;
  assert.equal(lab.ACE_LAB_WEBVIEW_RPC_URL, info.url);
  assert.equal(lab.ACE_LAB_WEBVIEW_RPC_TOKEN, info.token);
  assert.equal(status.katyusha.url, url);
  assert.equal(status.katyusha.managed, false);
  assert.ok(!JSON.stringify(status).includes(info.token));
  await h.pair.stop();
});

test("single-process lifecycle handles scoped restarts and rejects invalid targets", async () => {
  const a = supervisor();
  const status = await a.pair.start();
  assert.ok(status.ready && status.katyusha.ready && !status.katyusha.managed);
  assert.equal(a.children.length, 1);
  await assert.rejects(a.pair.restart("unknown" as never));
  assert.deepEqual(a.killed, []);
  await Promise.all([a.pair.restart("katyusha"), a.pair.restart("katyusha")]);
  assert.deepEqual(a.killed, [100]);
  a.live.delete(url);
  a.children[1].emit("exit", 1);
  assert.equal((await a.pair.getStatus()).pid, null);
  await a.pair.restart();
  await a.pair.restart("all");
  assert.deepEqual(a.killed, [100, 102]);
  await a.pair.stop();
  assert.deepEqual(a.killed.slice(-1), [103]);
});

test("existing Lab process stays unowned and is never stopped", async () => {
  const h = supervisor();
  h.live.add(url);
  const status = await h.pair.start();
  assert.ok(status.ready && status.katyusha.ready && !status.katyusha.managed && status.pid === null);
  assert.equal(h.children.length, 0);
  await h.pair.stop();
  assert.deepEqual(h.killed, []);
  assert.ok(h.live.has(url));
});

test("Lab startup allows 120 seconds by default and cleans up on timeout", async () => {
  const h = supervisor({}, true);
  const result = await h.pair.start();
  assert.ok(!result.ready && !result.katyusha.ready && result.error);
  assert.equal(h.runtime.now(), 120_000);
  assert.deepEqual(h.killed, [100]);
  await h.pair.stop();
});

test("Lab startup reports an early exit with bounded, redacted stderr", async () => {
  const h = supervisor({}, true);
  const wait = h.runtime.wait;
  h.runtime.wait = async ms => {
    await wait(ms);
    const child = h.children[0];
    child.stderr.write("old line\n" + "progress\n".repeat(25) + "token=" + "x".repeat(3000));
    child.stderr.write("HIDDEN\n");
    child.stderr.write("Authoriz");
    child.stderr.write("ation: Bearer HIDDEN\nCookie: HIDDEN\napi_key=HIDDEN\n");
    child.stderr.write('{"password":"HIDDEN"}\nclient_secret=HIDDEN\naccess_token=HIDDEN\n');
    child.stderr.write("https://example.invalid/auth?code=HIDDEN\n");
    child.emit("exit", 7);
    child.stderr.end("sqlite3.OperationalError: disk full");
    child.emit("close", 7);
    // An in-flight wait must not delay exit reporting.
    await new Promise<void>(() => {});
  };
  const status = await h.pair.start();
  assert.equal(status.ready, false);
  assert.equal(status.pid, null);
  assert.equal(h.runtime.now(), 250);
  assert.deepEqual(h.killed, []);
  assert.match(status.error!, /exited.*7/i);
  assert.match(status.error!, /disk full/);
  assert.doesNotMatch(status.error!, /HIDDEN|old line/);
  assert.ok(status.error!.split("\n").length <= 21);
  assert.ok(status.error!.length < 2200);
});

test("Lab startup honors a short timeout and includes sanitized stderr", async () => {
  const h = supervisor({ ACE_LAB_STARTUP_TIMEOUT_MS: "1250" }, true);
  const wait = h.runtime.wait;
  h.runtime.wait = async ms => {
    if (!h.runtime.now()) h.children[0].stderr.write("Backing up database\nBearer HIDDEN");
    await wait(ms);
  };
  const status = await h.pair.start();
  assert.equal(h.runtime.now(), 1250);
  assert.deepEqual(h.killed, [100]);
  assert.match(status.error!, /health check timed out/);
  assert.match(status.error!, /Backing up database/);
  assert.doesNotMatch(status.error!, /HIDDEN/);
});

test("Lab startup clamps positive integers and ignores invalid timeouts", async () => {
  for (const [value, expected] of [["1", 1000], ["900000", 600_000], ["0", 120_000],
    ["1.5", 120_000], ["Infinity", 120_000], ["invalid", 120_000]] as const) {
    const h = supervisor({ ACE_LAB_STARTUP_TIMEOUT_MS: value }, true);
    await h.pair.start();
    assert.equal(h.runtime.now(), expected, value);
  }
});

test("quit invalidates pending probes", async () => {
  const h = supervisor();
  let release!: (ready: boolean) => void;
  h.runtime.probe = () => new Promise(resolve => { release = resolve; });
  const start = h.pair.start();
  await Promise.resolve();
  const stop = h.pair.stop();
  release(false);
  await Promise.all([start, stop]);
  assert.equal(h.children.length, 0);
});

test("pinned Studio stays on its origin across navigation and redirects", async () => {
  const { manager, views, visible, events } = harness();
  const id = "ace-studio-primary";
  assert.equal(katyushaUrl, url);
  for (const bad of ["https://example.org/", "http://127.0.0.1:8766/", "http://127.0.0.1:87880/", "acefile://other/x"]) {
    await assert.rejects(manager.open({ id, url: bad }));
  }
  await manager.open({ id, url: url + "/" });
  views[0].popup({ url: "https://example.org/" } as Electron.HandlerDetails);
  views[0].popup({ url: url + "/data" } as Electron.HandlerDetails);
  assert.deepEqual(events, [{ id, type: "new_tab", value: url + "/data" }]);
  await assert.rejects(manager.open({ id, url: url + "/" }));
  await manager.navigate({ id, url: url + "/data" });
  await assert.rejects(manager.navigate({ id, url: "https://example.org/" }));
  for (const event of ["will-redirect", "will-navigate", "will-frame-navigate"]) {
    let blocked = false;
    views[0].emit(event, { url: "https://example.org", preventDefault() { blocked = true; } });
    assert.ok(blocked);
  }
  Object.assign(views[0].navigationHistory, {
    getActiveIndex: () => 1, getEntryAtIndex: () => ({ url: "https://example.org/" }),
  });
  manager.goBack({ id });
  manager.goForward({ id });
  assert.deepEqual(views[0].calls, []);
  await manager.open({ id: "other", url: "https://example.org/" });
  manager.bounds({ id, ...viewport });
  manager.bounds({ id: "other", ...viewport });
  for (let i = 0; i < 10; i++) {
    manager.show({ id });
    manager.hideAll();
    assert.equal(visible.size, 0);
    manager.show({ id: "other" });
    assert.deepEqual([...visible], [views[1]]);
  }
  assert.equal(views[0].loads.length, 2);
});

async function rpcHarness(t: test.TestContext) {
  const h = harness();
  const server = new WebViewRpcServer(h.manager, __dirname);
  const { url, token } = await server.start();
  t.after(() => server.stop());
  assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert.match(token, /^[a-f0-9]{64}$/);
  async function call(route: string, body?: object, status = 200, auth = token) {
    const response = await fetch(url + route, {
      method: body ? "POST" : "GET", body: JSON.stringify(body),
      headers: auth ? { Authorization: "Bearer " + auth } : {},
    });
    const data = await response.json();
    assert.equal(response.status, status, JSON.stringify(data));
    return data;
  }
  return { ...h, server, call };
}

test("RPC requires bearer auth, validates URLs and respects control modes", async t => {
  const { call, server, events } = await rpcHarness(t);
  await call("/tabs", undefined, 401, "");
  await call("/open", {}, 401, "0".repeat(64));
  assert.deepEqual(await call("/tabs"), { tabs: [], agent_control: { mode: "interactive", last_action: null } });
  assert.equal((await call("/inspect", {}, 404)).error.code, "no_tab");
  const url = "acefile://project/report.html";
  for (const bad of ["javascript:bad", "file:///tmp/a", "acefile:///x", "bad"]) {
    assert.equal((await call("/open", { url: bad }, 400)).error.code, "invalid_url");
  }
  const { id } = await call("/open", { url, activate: true });
  await call("/open", { url: "https://example.org", activate: false });
  assert.deepEqual(events, [{ id, type: "new_tab", value: url }]);
  assert.ok((await call("/tabs")).tabs.every((tab: {visible: boolean}) => !tab.visible));
  await call("/act", { action: "eval" }, 400);
  for (const mode of ["read_only", "locked"] as const) {
    server.setAgentControl(mode);
    assert.equal(events.at(-1)?.type, "agent_control");
    assert.equal((await call("/tabs")).agent_control.mode, mode);
    assert.equal((await call("/act", { action: "click" }, 403)).error.code, "agent_control_disabled");
  }
  assert.equal((await call("/open", { url }, 403)).error.code, "agent_control_disabled");
  assert.throws(() => server.setAgentControl("bad" as never));
});

// Run the actual page scripts against a small DOM, including native value setters.
class Input {
  tagName = "INPUT";
  disabled = false;
  textContent = "";
  parentElement?: Input;
  form?: Input;
  events: string[] = [];
  constructor(public type = "text", public name = "", public attrs: Record<string, string> = {}) {}
  get id() { return this.attrs.id; }
  get value() { return this.attrs.value ?? ""; }
  set value(value: string) { this.attrs.value = value; }
  getAttribute(key: string) { return this.attrs[key] ?? null; }
  setAttribute(key: string, value: string) { this.attrs[key] = value; }
  removeAttribute(key: string) { delete this.attrs[key]; }
  getBoundingClientRect() { return { x: 1, y: 2, width: 3, height: 4 }; }
  click() { this.events.push("click"); }
  dispatchEvent(event: Event) { this.events.push(event.type); }
}

class Select extends Input { tagName = "SELECT"; }

function page(url: string, inputs: Input[]) {
  const document = {
    title: "Report", activeElement: inputs[0], body: { innerText: "x".repeat(22000) },
    querySelectorAll: (s: string) => s === "[data-ace-ref]" ? inputs.filter(i => i.attrs["data-ace-ref"]) : inputs,
    querySelector: (s: string) => inputs.find(i => s === "#" + i.id || s === '[data-ace-ref="' + i.attrs["data-ace-ref"] + '"]'),
  };
  const window = { innerWidth: 800, innerHeight: 600, scrollX: 0, scrollY: 0,
    scrollBy(_x: number, y: number) { this.scrollY += y; } };
  return { document, window, location: new URL(url), URL, Event, HTMLInputElement: Input,
    KeyboardEvent: class extends Event {}, setTimeout };
}

test("RPC inspect caps text and refs, masking password and hidden secrets without storage access", async t => {
  const { call, views } = await rpcHarness(t);
  const url = "https://example.org/";
  const { id } = await call("/open", { url });
  const inputs = [new Input("password"), new Input("hidden", "CSRF_token"),
    new Input("hidden", "", { id: "apiKey" }), ...Array.from({ length: 120 }, () => new Input())];
  inputs.forEach(i => i.value = i.type === "text" ? "normal" : "sensitive-value");
  views[0].page = page(url, inputs);
  assert.doesNotMatch(sanitizeInspectScript(), /cookie|localStorage|sessionStorage/i);
  const result = await call("/inspect", {});
  assert.equal(result.id, id);
  assert.equal(result.text_excerpt.length, 6000);
  assert.equal(result.elements.length, 120);
  assert.equal(inputs[119].attrs["data-ace-ref"], "e120");
  assert.doesNotMatch(JSON.stringify(result), /sensitive-value/);
  for (const item of result.elements.slice(0, 3)) assert.equal(item.value_redacted, "[REDACTED]");
  assert.equal((await call("/inspect", { max_text_chars: 40000 })).text_excerpt.length, 20000);
  assert.equal((await call("/inspect", { max_text_chars: 12 })).text_excerpt.length, 12);
});

test("RPC blocks auth and payment origins, BRAIN submission ancestors and Enter on associated forms", async t => {
  const { call, views, server } = await rpcHarness(t);
  const url = "https://platform.worldquantbrain.com/research";
  await call("/open", { url });
  const input = new Input("text", "", { id: "target" });
  const dom = page(url, [input]);
  views[0].page = dom;
  const click = { action: "click", selector: "#target" };
  for (const host of ["accounts.google.com", "login.microsoftonline.com", "tenant.auth0.com",
    "stripe.com", "www.paypal.com", "checkout.foo.org", "platform.worldquantbrain.com/sign-in",
    "worldquantbrain.com/login", "www.worldquantbrain.com/oauth/x", "x.worldquantbrain.com/account/security"]) {
    const blocked = "https://" + host;
    assert.ok(isBlockedOrigin(blocked));
    views[0].emit("did-navigate", {}, blocked);
    assert.equal((await call("/act", click, 403)).error.code, "webview_origin_blocked");
  }
  views[0].emit("did-navigate", {}, url);
  dom.location = new URL("https://checkout.example.org/");
  assert.equal((await call("/act", click, 403)).error.code, "webview_origin_blocked");
  dom.location = new URL(url);
  assert.ok(!isBlockedOrigin("https://paypal.com.example.org"));
  assert.ok(isSubmitRisk({ title: "Submit alpha" }) && !isSubmitRisk({ id: "resubmit" }));
  const parent = new Input("button", "", { "data-testid": "alpha-submit" });
  parent.tagName = "BUTTON";
  input.parentElement = parent;
  const expected = { code: "zero_auto_submit", message: "Alpha submission via agent WebView is strictly blocked." };
  assert.deepEqual((await call("/act", click, 403)).error, expected);
  input.parentElement = undefined;
  input.attrs["aria-label"] = "Submit alpha";
  assert.deepEqual((await call("/act", click, 403)).error, expected);
  input.removeAttribute("aria-label");
  input.form = new Input("", "", { action: "/submit" });
  input.form.tagName = "FORM";
  assert.deepEqual((await call("/act", { action: "press_key", key: "Enter" }, 403)).error, expected);
  assert.deepEqual(input.events, []);
  assert.equal(server.getAgentControl().last_action, null);
});

test("RPC acts on the visible tab, clamps scroll and reports only successful activity", async t => {
  const { call, views, events, server, manager } = await rpcHarness(t);
  const url = "https://example.org/";
  await call("/open", { url, activate: false });
  const { id } = await call("/open", { url, activate: true });
  manager.bounds({ id, ...viewport });
  manager.show({ id });
  const input = new Input("text", "", { id: "target" });
  const select = new Select("select-one", "", { id: "choices" });
  const dom = page(url, [input, select]);
  views[1].page = dom;
  await call("/inspect", {});
  await call("/act", { action: "scroll", delta_y: 9000 });
  assert.equal(dom.window.scrollY, 5000);
  const value = 'quoted "input"';
  await call("/act", { action: "fill", selector: "#target", value });
  assert.equal(input.value, value);
  await call("/act", { action: "wait_for", selector: "#target" });
  await call("/act", { action: "select", ref: "e2", value: "one" });
  assert.equal(select.value, "one");
  assert.deepEqual(select.events, ["input", "change"]);
  await call("/act", { action: "press_key", key: "Escape" });
  assert.equal((await call("/act", { action: "click", ref: "e1" })).ok, true);
  assert.deepEqual(input.events, ["input", "change", "keydown", "keyup", "click"]);
  assert.equal((await call("/act", { action: "click", ref: "e3" }, 404)).error.code, "element_not_found");
  assert.equal((await call("/act", { action: "wait_for", selector: "#missing", timeout_ms: 1 }, 404)).error.code,
    "element_not_found");
  const last = server.getAgentControl().last_action;
  assert.ok(last?.at && last.ref === "e1" && last.tab_id === id && last.action === "click");
  assert.deepEqual(events.at(-1), { id, type: "agent_activity", value: last });
});

test("RPC screenshot captures a hidden tab and prunes only the oldest PNGs beyond 30", async t => {
  const { call, visible, rectangles } = await rpcHarness(t);
  const url = "https://example.org/";
  await call("/open", { url });
  const dir = join(__dirname, "state", "webview_shots");
  const names = Array.from({ length: 32 }, (_, i) => i + ".png").reverse();
  const removed: string[] = [];
  t.mock.method(fs, "mkdir", async () => {});
  const write = t.mock.method(fs, "writeFile", async () => {});
  t.mock.method(fs, "readdir", async () => [...names, "keep.txt"]);
  t.mock.method(fs, "stat", async (path: string) => ({ mtimeMs: parseInt(path.slice(dir.length + 1)) }));
  t.mock.method(fs, "unlink", async (path: string) => { removed.push(path); });
  const shot = await call("/screenshot", {});
  assert.equal(visible.size, 0);
  assert.deepEqual(rectangles, [{ x: 0, y: 0, width: 1280, height: 720 }]);
  assert.equal(shot.width, 800);
  assert.equal(shot.height, 600);
  assert.equal(shot.url, url);
  assert.ok(shot.path.startsWith(dir));
  assert.match(shot.path, /shot_\d+_[a-f0-9]+\.png$/);
  assert.equal(write.mock.calls[0].arguments[0], shot.path);
  assert.deepEqual(write.mock.calls[0].arguments[1], Buffer.from("png"));
  assert.deepEqual(removed, [join(dir, "0.png"), join(dir, "1.png"), join(dir, "2.png")]);
});

test("isSafeExternalUrl allows clean http/https verification links and blocks unsafe schemes", () => {
  assert.equal(isSafeExternalUrl("https://api.worldquantbrain.com/authentication/persona?inquiry=123"), true);
  assert.equal(isSafeExternalUrl("http://127.0.0.1:8766/"), true);
  for (const bad of [
    "",
    "file:///C:/Windows/win.ini",
    "javascript:alert(1)",
    "shell:open",
    "ms-msdt:x",
    "https://user:pass@example.com/auth",
    "https://api.worldquantbrain.com/authentication/x\nInjected",
    123,
    null,
  ]) {
    assert.equal(isSafeExternalUrl(bad), false, String(bad));
  }
});
