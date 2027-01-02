import { api } from "./api";
import type { DraftExpr, StudioContext } from "./types";

export type Row = Record<string, unknown>;
export function isRow(value: unknown): value is Row {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
export const object = (value: unknown): Row => isRow(value) ? value : {};
export const str = (value: unknown) => typeof value === "string" ? value : "";
export const num = (value: unknown) => typeof value === "number" && Number.isFinite(value) ? value : undefined;
export function rowList(value: unknown, key = "items"): Row[] | undefined {
  const data = object(value);
  const list: unknown[] | undefined = [value, data[key], data.items, data.runs, data.data].find(Array.isArray);
  return list?.filter(isRow);
}
export const rows = (value: unknown, key?: string) => rowList(value, key) ?? [];
export class StudioError extends Error {
  constructor(readonly code: string, readonly status: number, message: string = code) {
    super(message);
    this.name = "StudioError";
  }
}

export async function studioFetch<T = unknown>(path: string, opts: RequestInit = {}): Promise<T> {
  const response = await fetch("/api/studio/" + path.replace(/^\/+/, ""), opts);
  let data: unknown;
  try { data = await response.json(); }
  catch {
    if (response.ok) throw new StudioError("invalid_json", response.status, "Invalid response from the quant engine.");
  }
  const body = object(data);
  const error = object(body.error ?? body.detail);
  const status = response.status;
  if (!response.ok) {
    const detail = str(body.detail) || str(body.error);
    const code = str(error.code) || str(body.code) ||
      (status === 503 ? "studio_offline" : detail || "http_" + status);
    const issue = rows(body.detail)[0];
    throw new StudioError(code, status, str(error.message) || str(body.message) || detail || str(issue?.msg) || code);
  }
  if (!isRow(data) && !Array.isArray(data))
    throw new StudioError("invalid_response", status, "Unexpected response from the quant engine.");
  return data as T;
}
export const studioPost = (path: string, body: unknown = {}) => studioFetch(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

export function alphaDatabasePath(filters: Record<string, string>, offset: number, limit: number) {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  for (const [name, value] of Object.entries(filters)) if (value.trim()) query.set(name, value.trim());
  return "analytics/alphas?" + query;
}

export function alphaDossierPath(id: string, legacy = false) {
  return "analytics/alpha/" + encodeURIComponent(id) + "/dossier" + (legacy ? "?legacy=true" : "");
}

export function studioJobResult(job: Row) {
  if (isRow(job.result)) return job.result;
  try { return object(JSON.parse(str(job.result_json))); }
  catch { return object(job.result_summary); }
}

function validIds(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(id => typeof id === "string");
}
export function isStudioContext(value: unknown): value is StudioContext {
  const ctx = object(value);
  return !!str(ctx.region) && !!str(ctx.instrument) && !!str(ctx.universe) && !!str(ctx.neutralization)
    && [ctx.delay, ctx.decay, ctx.truncation].every(Number.isFinite)
    && validIds(ctx.selected_datasets) && validIds(ctx.selected_fields)
    && Array.isArray(ctx.draft_expressions) && ctx.draft_expressions.every((d: unknown) =>
      isRow(d) && !!str(d.id) && !!str(d.expression) && !!str(d.source) &&
      (d.hypothesis == null || typeof d.hypothesis === "string") &&
      (d.validation_status == null || typeof d.validation_status === "string"))
    && [ctx.active_run_id, ctx.active_alpha_id].every(id => id == null || typeof id === "string");
}
async function contextRequest(pid: string, ctx?: StudioContext) {
  const data = await api<unknown>("/projects/" + encodeURIComponent(pid) + "/studio-context", ctx ? "PUT" : "GET", ctx);
  if (!isStudioContext(data)) throw new Error("Invalid project research context.");
  return data;
}
export const getStudioContext = (pid: string) => contextRequest(pid);
export const putStudioContext = (pid: string, ctx: StudioContext) => contextRequest(pid, ctx);

export function invertExpr(expr: string) {
  const text = expr.trim();
  if (!text) return "";
  if (text.startsWith("-(") && text.endsWith(")")) {
    let depth = 0;
    for (let i = 1; i < text.length; i++) {
      if (text[i] === "(") depth++;
      if (text[i] === ")" && --depth === 0) {
        if (i === text.length - 1) return text.slice(2, -1).trim();
        break;
      }
    }
  }
  return "-(" + text + ")";
}

export function draft(expression: string, source: DraftExpr["source"], hypothesis?: string): DraftExpr {
  return { id: crypto.randomUUID(), expression: expression.trim(), source, hypothesis,
    validation_status: "unvalidated", created_at: new Date().toISOString() };
}
export function scopeLabel(ctx: StudioContext) {
  return [ctx.region, "D" + ctx.delay, ctx.universe, ctx.neutralization].join(" · ");
}
export function scopeQuery({ instrument, region, delay, universe }: StudioContext) {
  return new URLSearchParams({ instrument, region, delay: String(delay), universe });
}
