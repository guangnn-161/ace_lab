import { isRow, object, str, StudioError, type Row } from "./studioApi";

export const SUPER_STRATEGY_IDS = [
  "staged_grid",
  "adaptive_tpe_map",
  "selection_sweep",
  "combo_evolution",
  "source_sensitivity",
] as const;
export type SuperStrategyId = typeof SUPER_STRATEGY_IDS[number];

export type SuperScopeInput = {
  instrument: string;
  region: string;
  delay: number;
  universe: string;
  neutralization: string;
  decay: number;
  truncation: number;
  test_period: string;
  selection_limit: number;
  selection_handling: "POSITIVE" | "NON_ZERO" | "NON_NAN";
};

export type SuperDraftInput = {
  strategy_id: SuperStrategyId;
  params: Row;
  seed: number;
  send_cap: number;
  preview_cap: number;
  max_rounds: number;
  scopes: SuperScopeInput[];
};

export type SuperSelectionQuote =
  | { purpose: "ROUND"; scope_ids: string[]; pair_ids: string[]; proposal_cap: number }
  | { purpose: "SELECTION_PREVIEW"; scope_ids: string[]; selection_ids: string[]; proposal_cap: number }
  | { purpose: "SOURCE_SENSITIVITY"; study_key: string };

async function superFetch<T = Row>(
  suffix: string,
  {
    method = "GET",
    body,
    projectId,
  }: { method?: "GET" | "POST"; body?: unknown; projectId?: string } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (method === "POST") headers["Content-Type"] = "application/json";
  if (projectId) headers["X-Ace-Lab-Project-Id"] = projectId;
  const response = await fetch("/api/studio/master-super" + suffix, {
    method,
    headers,
    body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
  });
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    if (response.ok) {
      throw new StudioError("INVALID_JSON", response.status, "Invalid response from Master SuperAlphas.");
    }
  }
  const envelope = object(data);
  const err = object(envelope.error ?? envelope.detail);
  if (!response.ok) {
    const rawCode =
      str(err.code) ||
      str(envelope.code) ||
      (response.status === 503 ? "studio_offline" : "http_" + response.status);
    const code = rawCode.toLowerCase() === "zero_auto_submit" ? "ZERO_AUTO_SUBMIT" : rawCode;
    const message = str(err.message) || str(envelope.message) || str(envelope.detail) || code;
    throw new StudioError(code, response.status, message);
  }
  if (!isRow(data)) {
    throw new StudioError("INVALID_RESPONSE", response.status, "Unexpected response from Master SuperAlphas.");
  }
  return data as T;
}

function pageQuery(params: Record<string, string | number | undefined | null>): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && String(value) !== "") {
      q.set(key, String(value));
    }
  }
  const encoded = q.toString();
  return encoded ? "?" + encoded : "";
}

const enc = (id: string) => encodeURIComponent(id);

export const superApi = {
  vocab: (projectId?: string) => superFetch("/vocab", { projectId }),
  strategies: (projectId?: string) => superFetch("/strategies", { projectId }),
  runs: (projectId?: string, state?: string, limit = 50, cursor?: string) =>
    superFetch("/runs" + pageQuery({ state, limit, cursor }), { projectId }),
  createRun: (draft: SuperDraftInput, projectId?: string, requestId = crypto.randomUUID()) =>
    superFetch("/runs", {
      method: "POST",
      projectId,
      body: { request_id: requestId, draft },
    }),
  runDetail: (runId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}`, { projectId }),
  validate: (selections: string[], combos: string[], ownOnly = false, projectId?: string) =>
    superFetch("/validate", {
      method: "POST",
      projectId,
      body: { selections, combos, own_only: ownOnly },
    }),
  expandTemplates: (
    templates: string[],
    variables: Record<string, string[]>,
    paired: string[][] = [],
    maxExpressions = 100,
    projectId?: string,
  ) =>
    superFetch("/expand-templates", {
      method: "POST",
      projectId,
      body: { templates, variables, paired, max_expressions: maxExpressions },
    }),
  stage: (
    runId: string,
    expectedRevision: number,
    scopeIds: string[],
    selections: string[],
    combos: string[],
    ownOnly = false,
    autoPair = true,
    projectId?: string,
  ) =>
    superFetch(`/runs/${enc(runId)}/stage`, {
      method: "POST",
      projectId,
      body: {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        scope_ids: scopeIds,
        selections,
        combos,
        own_only: ownOnly,
        auto_pair: autoPair,
      },
    }),
  importHistory: (runId: string, expectedRevision: number, dryRun = false, limit = 200, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/import-history`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, dry_run: dryRun, limit },
    }),
  sourceManifest: (
    runId: string,
    expectedRevision: number,
    payload: {
      study_key: string;
      as_of: string;
      selection: string;
      combo: string;
      scope_id: string;
      members: { id: string; group: string; weight: string }[];
      excluded?: string[];
    },
    projectId?: string,
  ) =>
    superFetch(`/runs/${enc(runId)}/source-manifest`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, excluded: [], ...payload },
    }),
  quote: (runId: string, expectedRevision: number, selection: SuperSelectionQuote, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/quote`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, selection },
    }),
  components: (runId: string, projectId?: string, kind?: "SELECTION" | "COMBO") =>
    superFetch(`/runs/${enc(runId)}/components` + pageQuery({ kind, limit: 100 }), { projectId }),
  pairs: (runId: string, projectId?: string, state?: string, scopeId?: string) =>
    superFetch(`/runs/${enc(runId)}/pairs` + pageQuery({ state, scope_id: scopeId, limit: 100 }), { projectId }),
  evaluations: (runId: string, projectId?: string, pairId?: string) =>
    superFetch(`/runs/${enc(runId)}/evaluations` + pageQuery({ pair_id: pairId, limit: 100 }), { projectId }),
  mapElites: (runId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/map`, { projectId }),
  rounds: (runId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/rounds` + pageQuery({ limit: 100 }), { projectId }),
  manifests: (runId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/manifests` + pageQuery({ limit: 100 }), { projectId }),
  evidence: (runId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/evidence` + pageQuery({ limit: 100 }), { projectId }),
  start: (runId: string, expectedRevision: number, quoteId: string, seal: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/start`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, quote_id: quoteId, seal },
    }),
  pause: (runId: string, expectedRevision: number, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/pause`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision },
    }),
  resume: (
    runId: string,
    expectedRevision: number,
    quote?: { quote_id: string; seal: string },
    projectId?: string,
  ) =>
    superFetch(`/runs/${enc(runId)}/resume`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, ...(quote ?? {}) },
    }),
  stop: (runId: string, expectedRevision: number, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/stop`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision },
    }),
  switchStrategy: (
    runId: string,
    expectedRevision: number,
    strategyId: SuperStrategyId,
    params: Row,
    seed: number,
    reason: string,
    projectId?: string,
  ) =>
    superFetch(`/runs/${enc(runId)}/switch-strategy`, {
      method: "POST",
      projectId,
      body: {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        strategy_id: strategyId,
        params,
        seed,
        reason,
      },
    }),
  reconcile: (runId: string, expectedRevision: number, receiptId: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/reconcile`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, receipt_id: receiptId },
    }),
  previewSelections: (runId: string, expectedRevision: number, quoteId: string, seal: string, projectId?: string) =>
    superFetch(`/runs/${enc(runId)}/preview-selections`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, quote_id: quoteId, seal },
    }),
};
