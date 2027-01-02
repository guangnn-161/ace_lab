import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

export const url = "http://127.0.0.1:8788";
export const katyushaUrl = url;
const lab = resolve(__dirname, "../..");

export function resolvePython(env: NodeJS.ProcessEnv = process.env): string {
  const override = env.ACE_LAB_PYTHON?.trim();
  if (override) return override;
  const candidates = [
    resolve(lab, ".venv/Scripts/python.exe"),
    resolve(lab, ".venv/bin/python"),
    resolve(lab, "../.venv/Scripts/python.exe"),
    resolve(lab, "../.venv/bin/python"),
  ];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return process.platform === "win32" ? "python" : "python3";
}

async function healthy(timeout: number, origin = url) {
  try {
    const response = await fetch(origin + "/api/v1/healthz", {
      redirect: "error", signal: AbortSignal.timeout(timeout),
    });
    return response.ok && (await response.json()).ok === true;
  } catch { return false; }
}

const runtime = {
  env: process.env,
  now: () => performance.now(),
  wait: (ms: number) => sleep(ms),
  probe: (origin: string, timeout: number) => healthy(timeout, origin),
  launch: (args: string[], cwd: string, env: NodeJS.ProcessEnv): ChildProcess =>
    spawn(resolvePython(env), args, {
      cwd, env, windowsHide: true, stdio: ["ignore", "ignore", "pipe"],
    }),
};

function startupTimeout(env: NodeJS.ProcessEnv) {
  const ms = Number(env.ACE_LAB_STARTUP_TIMEOUT_MS);
  return Number.isInteger(ms) && ms > 0 ? Math.min(600_000, Math.max(1_000, ms)) : 120_000;
}

function captureStartupStderr(child: ChildProcess) {
  const limit = 2048;
  const lines: string[] = [];
  let partial: string | null = "";
  const append = (line: string) => {
    line = line.replace(/[\x00-\x1f\x7f]/g, " ").trim();
    if (!line) return;
    // Drop sensitive lines in full, including URL queries and multi-value headers.
    if (/token|api[ _-]?key|cookie|authorization|bearer|pass(?:word|wd|phrase)|pwd|secret|https?:\/\/|\?\S+=/i.test(line))
      line = "[redacted]";
    lines.push(line);
    while (lines.length > 20 || Buffer.byteLength(lines.join("\n")) > limit) lines.shift();
  };
  const collect = (chunk: string) => {
    for (const [index, part] of chunk.split("\n").entries()) {
      if (index) {
        append(partial ?? "[truncated]");
        partial = "";
      }
      // Skip an oversized line until newline, so we never lose a credential label.
      if (partial !== null) partial = partial.length + part.length > limit ? null : partial + part;
    }
  };
  child.stderr?.setEncoding("utf8").on("data", collect);
  return () => {
    child.stderr?.off("data", collect).resume();
    append(partial ?? "[truncated]");
    return lines.length ? "\n" + lines.join("\n") : "";
  };
}

async function terminate(child?: ChildProcess) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  await new Promise<void>(done => {
    const timer = setTimeout(() => {
      if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    }, 3000);
    child.once("close", () => { clearTimeout(timer); done(); });
    child.kill("SIGTERM");
  });
}

export class Sidecar {
  private child?: ChildProcess;
  private error: string | null = null;
  private generation = 0;

  async getStatus() {
    const ready = await healthy(1000);
    return { ready, url, pid: this.child?.pid ?? null, error: ready ? null : this.error };
  }

  async start() {
    const generation = ++this.generation;
    const deadline = Date.now() + 15000;
    this.error = null;
    if (await healthy(1000)) return { ready: true, url };
    if (generation !== this.generation) return { ready: false, url };
    const child = spawn(resolvePython(process.env), [
      "-m", "ace_lab", "serve", "--host", "127.0.0.1", "--port", "8788",
    ], {
      cwd: resolve(lab, "backend"), windowsHide: true, stdio: "ignore",
      env: { ...process.env, ACE_LAB_HOME: process.env.ACE_LAB_HOME || resolve(lab, ".ace-lab") },
    });
    this.child = child;
    const ended = (message: string) => {
      if (this.child !== child) return;
      this.child = undefined;
      this.error = message;
    };
    child.once("error", err => ended(err.message));
    child.once("exit", code => ended("Backend exited (" + code + ")"));
    while (Date.now() < deadline && this.child === child) {
      await sleep(250);
      const remaining = deadline - Date.now();
      if (remaining > 0 && await healthy(Math.min(remaining, 1000)) && this.child === child)
        return { ready: true, url };
    }
    if (this.child === child) {
      await this.stop();
      this.error = "Backend health check timed out";
    }
    return { ready: false, url };
  }

  async stop() {
    ++this.generation;
    const child = this.child;
    this.child = undefined;
    await terminate(child);
  }
}

export type RestartTarget = "ace_lab" | "katyusha" | "all";
type Service = { url: string; child?: ChildProcess; error?: string; generation: number };
type Status = { ready: boolean; url: string; pid: number | null; error: string | null };
export type DualStatus = Status & { katyusha: Status & { managed: boolean } };

export function isTarget(value: unknown): value is RestartTarget {
  return value === "ace_lab" || value === "katyusha" || value === "all";
}

export class DualSidecar {
  #webviewRpc?: { url: string; token: string };
  private lab: Service = { url, generation: 0 };
  private queue = Promise.resolve();
  private pending = new Map<string, Promise<DualStatus>>();
  private stopping?: Promise<void>;

  constructor(private io = runtime) {}

  setWebViewRpc(info: { url: string; token: string }) { this.#webviewRpc = info; }

  private launch() {
    const env = { ...this.io.env };
    // Windows treats environment names case-insensitively, unlike this copied object.
    for (const key of Object.keys(env)) {
      if (/^ACE_LAB_WEBVIEW_RPC_(URL|TOKEN)$/i.test(key)) delete env[key];
      if (/^ACE_LAB_KATYUSHA_(URL|TOKEN)$/i.test(key)) delete env[key];
    }
    delete env.KATYUSHA_MCP_CALLERS;
    if (this.#webviewRpc) {
      env.ACE_LAB_WEBVIEW_RPC_URL = this.#webviewRpc.url;
      env.ACE_LAB_WEBVIEW_RPC_TOKEN = this.#webviewRpc.token;
    }
    env.ACE_LAB_HOME ||= resolve(lab, ".ace-lab");
    const host = ["--host", "127.0.0.1", "--port"];
    return this.io.launch(["-m", "ace_lab", "serve", ...host, "8788"], resolve(lab, "backend"), env);
  }

  private async release(service: Service) {
    ++service.generation;
    const child = service.child;
    service.child = undefined;
    await terminate(child);
  }

  private async ensure(service: Service) {
    const deadline = this.io.now() + startupTimeout(this.io.env);
    if (this.stopping || await this.io.probe(service.url, 1000) || this.stopping) return;
    if (service.child) return;
    service.error = undefined;
    const generation = ++service.generation;
    let child: ChildProcess;
    try {
      child = service.child = this.launch();
    } catch {
      service.error = "Service could not start";
      return;
    }
    const finishStderr = captureStartupStderr(child);
    const current = () => service.generation === generation && service.child === child;
    const closed = new Promise<void>(resolve => child.once("close", () => resolve()));
    const exited = new Promise<string>(resolve => {
      const ended = (code?: number | null, signal?: NodeJS.Signals | null) => {
        if (!current()) return;
        ++service.generation;
        service.child = undefined;
        service.error = "Service stopped";
        resolve(`Service exited during startup (${signal ?? code ?? "spawn failed"})`);
      };
      child.once("exit", ended);
      child.once("close", ended);
      child.on("error", () => {
        if (!child.pid) ended();
        else if (current()) service.error = "Service process error";
      });
    });
    const poll = async () => {
      while (current() && !this.stopping && this.io.now() < deadline) {
        await this.io.wait(Math.min(250, deadline - this.io.now()));
        if (!current() || this.stopping) return;
        const remaining = deadline - this.io.now();
        if (remaining > 0 && await this.io.probe(service.url, Math.min(1000, Math.ceil(remaining)))) return true;
      }
    };
    const result = await Promise.race([exited, poll()]);
    if (typeof result === "string") {
      // Node can deliver the last stderr bytes between exit and close.
      await Promise.race([closed, sleep(50)]);
      service.error = result + finishStderr();
    } else if (!result && current() && !this.stopping) {
      await this.release(service);
      service.error = "Service health check timed out" + finishStderr();
    } else {
      finishStderr();
    }
  }

  async getStatus(): Promise<DualStatus> {
    const generation = this.lab.generation;
    const ready = !this.stopping && await this.io.probe(this.lab.url, 1000)
      && generation === this.lab.generation;
    const lab: Status = { ready, url: this.lab.url, pid: this.lab.child?.pid ?? null,
      error: ready ? null : this.lab.error ?? "Service unavailable" };
    return { ...lab, katyusha: { ready: lab.ready, url, pid: lab.pid, error: lab.error, managed: false } };
  }

  private schedule(target: RestartTarget | "start") {
    if (this.stopping) return Promise.reject(new Error("Desktop is closing"));
    const existing = this.pending.get(target);
    if (existing) return existing;
    const work = this.queue.then(async () => {
      if (!this.stopping) {
        if (target !== "start") await this.release(this.lab);
        await this.ensure(this.lab);
      }
      return this.getStatus();
    }).finally(() => this.pending.delete(target));
    this.pending.set(target, work);
    this.queue = work.then(() => {}, () => {});
    return work;
  }

  start() { return this.schedule("start"); }

  restart(target: RestartTarget = "ace_lab") {
    if (!isTarget(target)) return Promise.reject(new Error("Invalid restart target"));
    return this.schedule(target);
  }

  stop() {
    this.stopping ??= this.queue.then(async () => {
      await this.release(this.lab);
    });
    return this.stopping;
  }
}
