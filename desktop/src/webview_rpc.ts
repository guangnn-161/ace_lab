import crypto from "node:crypto";
import fs from "node:fs/promises";
import { createServer, type IncomingMessage, type Server } from "node:http";
import { join } from "node:path";
import { allowed, type AgentControlMode, type AgentControlState, type WebViewManager } from "./webviews";

const actions = ["click", "fill", "select", "press_key", "scroll", "wait_for"] as const;
type Action = {
  action: typeof actions[number]; ref?: string; selector?: string; value?: string;
  key?: string; delta_y?: number; timeout_ms?: number;
};
type Params = Partial<Action> & { id?: string; url?: string; activate?: boolean; max_text_chars?: number };

class RpcError extends Error {
  constructor(readonly status: number, readonly code: string, message = code) { super(message); }
}

async function readBody(req: IncomingMessage): Promise<Params> {
  const chunks: Buffer[] = [];
  let length = 0;
  for await (const chunk of req) {
    length += chunk.length;
    if (length > 1_048_576) throw new RpcError(413, "request_too_large");
    chunks.push(chunk);
  }
  try {
    const body = JSON.parse(Buffer.concat(chunks).toString() || "{}");
    if (body && typeof body === "object" && !Array.isArray(body)) return body;
  } catch { /* Malformed JSON */ }
  throw new RpcError(400, "invalid_request");
}

function validateAction(p: Params): asserts p is Params & Action {
  if (!p.action || !actions.includes(p.action)) throw new RpcError(400, "invalid_action");
  if ((p.ref !== undefined && (typeof p.ref !== "string" || !/^e[1-9]\d*$/.test(p.ref))) ||
      (p.selector !== undefined && (typeof p.selector !== "string" || !p.selector || p.selector.length > 256)) ||
      (p.value !== undefined && typeof p.value !== "string") ||
      (p.key !== undefined && typeof p.key !== "string") ||
      (p.action === "press_key" && !p.key) ||
      ((p.action === "fill" || p.action === "select") && p.value === undefined) ||
      [p.delta_y, p.timeout_ms].some(n => n !== undefined && !Number.isInteger(n))) {
    throw new RpcError(400, "invalid_request");
  }
}

// These predicates are also embedded in the isolated world, so keep them self-contained.
export function isBlockedOrigin(url: string): boolean {
  try {
    const target = new URL(url);
    const host = target.hostname.toLowerCase().replace(/\.+$/, "");
    if (!host || !["http:", "https:", "acefile:"].includes(target.protocol)) return true;
    if (host.startsWith("checkout.") || ["accounts.google.com", "login.microsoftonline.com",
      "auth0.com", "stripe.com", "paypal.com"].some(domain => host === domain || host.endsWith("." + domain))) {
      return true;
    }
    return /(^|\.)worldquantbrain\.com$/.test(host) &&
      /\/(sign-?in|login|oauth|account\/security)(\/|$)/i.test(decodeURIComponent(target.pathname));
  } catch { return true; }
}

export function isSubmitRisk(meta: unknown): boolean {
  if (typeof meta === "string") return /\bsubmit\b|\/submit/i.test(meta);
  return !!meta && typeof meta === "object" && Object.values(meta).some(isSubmitRisk);
}

function inspectPage(limit: number) {
  const { innerWidth: width, innerHeight: height, scrollX, scrollY } = window;
  for (const element of document.querySelectorAll("[data-ace-ref]")) element.removeAttribute("data-ace-ref");
  const targets = document.querySelectorAll<HTMLElement>(
    "a[href],button,input,select,textarea,[role=button],[role=link],[tabindex],[contenteditable=true]",
  );
  const elements = Array.from(targets).slice(0, 120).map((element, i) => {
    const ref = "e" + (i + 1);
    element.setAttribute("data-ace-ref", ref);
    const tag = element.tagName.toLowerCase();
    const field = element as HTMLInputElement;
    const type = field.type || "";
    const sensitive = tag === "input" && (type === "password" ||
      (type === "hidden" && /token|csrf|secret|key|auth|pass/i.test(field.name + " " + field.id)));
    const { x, y, width, height } = element.getBoundingClientRect();
    const label = element.getAttribute("aria-label") || field.labels?.[0]?.innerText ||
      element.getAttribute("placeholder") || element.getAttribute("title") || element.innerText || "";
    return {
      ref, tag, role: element.getAttribute("role"), label: label.trim().slice(0, 256), type,
      href: tag === "a" ? (element as HTMLAnchorElement).href : null,
      value_redacted: sensitive ? "[REDACTED]" : typeof field.value === "string" ? field.value.slice(0, 512) : null,
      disabled: !!field.disabled || element.getAttribute("aria-disabled") === "true",
      rect: { x, y, width, height },
    };
  });
  return { url: location.href, title: document.title, viewport: { width, height, scrollX, scrollY },
    text_excerpt: (document.body?.innerText ?? "").slice(0, limit), elements };
}

export function sanitizeInspectScript(maxTextChars = 6000) {
  const limit = Number.isFinite(maxTextChars) ? Math.min(20000, Math.max(0, Math.trunc(maxTextChars))) : 6000;
  return "(" + inspectPage.toString() + ")(" + limit + ")";
}

// Recheck the live URL, then guard and act on the same node in one renderer turn.
async function actOnPage(p: Action, blocked: typeof isBlockedOrigin, risky: typeof isSubmitRisk) {
  const missing = { error: "element_not_found" };
  const selector = p.ref ? '[data-ace-ref="' + p.ref + '"]' : p.selector;
  const find = () => {
    try { return selector ? document.querySelector<HTMLElement>(selector) : null; }
    catch { return null; }
  };
  const timeout = Math.max(100, Math.min(15000, p.timeout_ms ?? 5000));
  const deadline = Date.now() + timeout;
  let target = find();
  if (p.action === "wait_for") {
    while ((selector && !target) || (p.value && !(target ?? document.body)?.innerText?.includes(p.value))) {
      if (Date.now() >= deadline) return missing;
      await new Promise(resolve => setTimeout(resolve, Math.min(50, deadline - Date.now())));
      target = find();
    }
  }
  if (blocked(location.href)) return { error: "webview_origin_blocked" };
  if (selector && !target) return missing;
  if (p.action === "press_key" && !target) target = document.activeElement as HTMLElement | null;

  if (/(^|\.)worldquantbrain\.com\.*$/i.test(location.hostname)) {
    const attributes = ["aria-label", "title", "id", "name", "data-testid", "href", "action", "formaction"];
    const matches = (el: Element) => {
      const input = el as HTMLInputElement;
      const button = el.tagName === "INPUT" && /^(submit|button|image)$/.test(input.type);
      return risky([el.textContent, ...attributes.map(key => el.getAttribute(key)),
        button ? [input.type, input.value] : null]);
    };
    const dangerous = (el: Element | null) => {
      if (!el) return false;
      if (matches(el)) return true;
      const form = (el as HTMLInputElement).form;
      if (form && matches(form)) return true;
      for (let parent = el.parentElement; parent; parent = parent.parentElement) {
        if (/^(button|a|form)$/i.test(parent.tagName) && matches(parent)) return true;
      }
      return false;
    };
    if (dangerous(target) || (p.action === "press_key" && p.key === "Enter" && dangerous(document.activeElement))) {
      return { error: "zero_auto_submit" };
    }
  }

  if (p.action === "scroll") {
    const delta = Math.max(-5000, Math.min(5000, p.delta_y ?? 0));
    window.scrollBy(0, delta);
    return { detail: { delta_y: delta } };
  }
  if (p.action === "wait_for") return { detail: { found: true } };
  if (!target) return missing;
  if (p.action === "click") {
    target.click();
  } else if (p.action === "press_key") {
    for (const type of ["keydown", "keyup"]) {
      target.dispatchEvent(new KeyboardEvent(type, { key: p.key, bubbles: true, cancelable: true }));
    }
  } else {
    const prototype = target instanceof HTMLInputElement ? HTMLInputElement.prototype :
      target instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype :
      target instanceof HTMLSelectElement ? HTMLSelectElement.prototype : null;
    if (!prototype || (p.action === "select" && target.tagName !== "SELECT")) return missing;
    Object.getOwnPropertyDescriptor(prototype, "value")!.set!.call(target, p.value);
    for (const type of ["input", "change"]) target.dispatchEvent(new Event(type, { bubbles: true }));
  }
  return { detail: { ref: p.ref ?? null } };
}

function actionScript({ action, ref, selector, key, value, delta_y, timeout_ms }: Action) {
  const args = JSON.stringify({ action, ref, selector, key, value, delta_y, timeout_ms });
  return "(" + actOnPage.toString() + ")(" + args + "," +
    isBlockedOrigin.toString() + "," + isSubmitRisk.toString() + ")";
}

async function runScript(contents: ReturnType<WebViewManager["getWebContents"]>, code: string) {
  if (contents.executeJavaScriptInIsolatedWorld) {
    return contents.executeJavaScriptInIsolatedWorld(1001, [{ code }]);
  }
  if (!contents.executeJavaScript) throw new RpcError(503, "script_unavailable");
  return contents.executeJavaScript(code);
}

export class WebViewRpcServer {
  private server?: Server;
  private state: AgentControlState = { mode: "interactive", last_action: null };
  private shots = Promise.resolve();

  constructor(private views: WebViewManager, private aceLabHome: string) {}

  getAgentControl() { return structuredClone(this.state); }

  setAgentControl(mode: AgentControlMode) {
    if (!["interactive", "read_only", "locked"].includes(mode)) throw new Error("Invalid agent control mode");
    this.state.mode = mode;
    this.views.emitAgentControl(this.getAgentControl());
    return this.getAgentControl();
  }

  async start() {
    if (this.server) throw new Error("RPC already started");
    const token = crypto.randomBytes(32).toString("hex");
    const expected = Buffer.from("Bearer " + token);
    const server = this.server = createServer(async (req, res) => {
      res.setHeader("Content-Type", "application/json");
      res.setHeader("Cache-Control", "no-store");
      try {
        const supplied = Buffer.from(req.headers.authorization ?? "");
        if (supplied.length !== expected.length || !crypto.timingSafeEqual(supplied, expected)) {
          throw new RpcError(401, "unauthorized");
        }
        res.end(JSON.stringify(await this.handle(req)));
      } catch (err) {
        const error = err instanceof RpcError ? err : new RpcError(500, "webview_error");
        res.statusCode = error.status;
        res.end(JSON.stringify({ error: { code: error.code, message: error.message } }));
      }
    });
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("WebView RPC unavailable");
    return { url: "http://127.0.0.1:" + address.port, token };
  }

  async stop() {
    const server = this.server;
    this.server = undefined;
    if (server) await new Promise<void>(resolve => {
      server.close(() => resolve());
      server.closeAllConnections();
    });
    await this.shots;
  }

  private async handle(req: IncomingMessage) {
    if (req.method === "GET" && req.url === "/tabs") {
      return { tabs: this.views.list(), agent_control: this.getAgentControl() };
    }
    if (req.method !== "POST" || !["/open", "/inspect", "/screenshot", "/act"].includes(req.url ?? "")) {
      throw new RpcError(404, "not_found");
    }
    const params = await readBody(req);
    if (req.url === "/open") {
      if (this.state.mode === "locked") throw new RpcError(403, "agent_control_disabled");
      const id = crypto.randomUUID();
      if (typeof params.url !== "string" || !allowed(id, params.url)) throw new RpcError(400, "invalid_url");
      const result = await this.views.open({ id, url: params.url });
      if (params.activate !== false) {
        this.views.emitNewTab(id);
        this.views.show({ id });
      }
      return result;
    }
    if (req.url === "/act" && this.state.mode !== "interactive") throw new RpcError(403, "agent_control_disabled");
    const tabs = this.views.list();
    const tab = params.id === undefined ? tabs.find(t => t.visible) ?? tabs[0] : tabs.find(t => t.id === params.id);
    if (!tab) throw new RpcError(404, "no_tab");
    const { id, url, title } = tab;
    const contents = this.views.getWebContents(id);
    if (req.url === "/inspect") {
      return { ...await runScript(contents, sanitizeInspectScript(params.max_text_chars)), id };
    }
    if (req.url === "/screenshot") {
      if (!contents.capturePage) throw new RpcError(503, "capture_unavailable");
      const image = await contents.capturePage();
      const dir = join(this.aceLabHome, "state", "webview_shots");
      const path = join(dir, "shot_" + Date.now() + "_" + crypto.randomBytes(8).toString("hex") + ".png");
      const save = this.shots.then(async () => {
        await fs.mkdir(dir, { recursive: true });
        await fs.writeFile(path, image.toPNG(), { flag: "wx" });
        const older = (await fs.readdir(dir)).filter(name => /\.png$/i.test(name) && join(dir, name) !== path);
        const files = await Promise.all(older.map(async name => {
          const file = join(dir, name);
          return { file, time: (await fs.stat(file)).mtimeMs };
        }));
        files.sort((a, b) => a.time - b.time);
        for (const { file } of files.slice(0, -29)) await fs.unlink(file);
      });
      this.shots = save.catch(() => {});
      await save;
      return { path, ...image.getSize(), url, title };
    }
    validateAction(params);
    if (isBlockedOrigin(url)) throw new RpcError(403, "webview_origin_blocked");
    const result = await runScript(contents, actionScript(params));
    if (result.error === "zero_auto_submit") {
      throw new RpcError(403, result.error, "Alpha submission via agent WebView is strictly blocked.");
    }
    if (result.error === "webview_origin_blocked") throw new RpcError(403, result.error);
    if (result.error) throw new RpcError(404, "element_not_found");
    const { action, ref } = params;
    this.state.last_action = { action, ref: ref ?? null, tab_id: id, at: new Date().toISOString() };
    this.views.emitAgentActivity(id, this.state.last_action);
    return { ok: true, id, action, detail: result.detail };
  }
}
