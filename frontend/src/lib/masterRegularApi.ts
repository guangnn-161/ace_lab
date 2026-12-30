import { isRow, object, str, StudioError, type Row } from "./studioApi";
import type { ResearchTrack } from "./types";

export const STRATEGY_IDS = [
  "staged_batch",
  "evolution",
  "memetic",
  "forge",
  "closed_loop",
  "rescue_tuner",
  "transfer",
] as const;
export type StrategyId = typeof STRATEGY_IDS[number];

export type MasterScopeInput = {
  instrument: string;
  region: string;
  delay: number;
  universe: string;
  neutralization: string;
  decay: number;
  truncation: number;
  test_period: string;
  pasteurization: string;
  unit_handling: string;
  nan_handling: string;
  max_trade: string;
  visualization: boolean;
};

export type MasterDraftInput = {
  strategy_id: StrategyId;
  params: Row;
  seed: number;
  track: ResearchTrack;
  scopes: MasterScopeInput[];
  send_cap: number;
  catalog_cap: number;
  max_rounds: number;
};

export type MasterSelection =
  | {
      purpose: "ROUND";
      scope_ids: string[];
      candidate_ids: string[];
      term_ids: string[];
      proposal_cap: number;
    }
  | {
      purpose: "VERIFY";
      study_id: number;
      candidate_ids: string[];
      scope_ids: string[];
    }
  | {
      purpose: "CATALOG";
      scope_ids: string[];
      dataset_ids: string[];
      max_requests: number;
    };

export type MasterSourceSelector = {
  kind: "sim_results" | "trials" | "mp_evaluation";
  ref: string;
};

async function masterFetch<T = Row>(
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
  const response = await fetch("/api/studio/master-regular" + suffix, {
    method,
    headers,
    body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
  });
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    if (response.ok) {
      throw new StudioError("INVALID_JSON", response.status, "Invalid response from Master Regular.");
    }
  }
  const envelope = object(data);
  const err = object(envelope.error ?? envelope.detail);
  if (!response.ok) {
    const rawCode = str(err.code) || str(envelope.code) || (response.status === 503 ? "studio_offline" : "http_" + response.status);
    const code = rawCode.toLowerCase() === "zero_auto_submit" ? "ZERO_AUTO_SUBMIT" : rawCode;
    const message = str(err.message) || str(envelope.message) || str(envelope.detail) || code;
    throw new StudioError(code, response.status, message);
  }
  if (!isRow(data)) {
    throw new StudioError("INVALID_RESPONSE", response.status, "Unexpected response from Master Regular.");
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

export const masterApi = {
  strategies: (projectId?: string) => masterFetch("/strategies", { projectId }),
  runs: (projectId?: string, state?: string, limit = 50, cursor?: string) =>
    masterFetch("/runs" + pageQuery({ state, limit, cursor }), { projectId }),
  createRun: (draft: MasterDraftInput, projectId?: string, requestId = crypto.randomUUID()) =>
    masterFetch("/runs", {
      method: "POST",
      projectId,
      body: { request_id: requestId, draft },
    }),
  runDetail: (runId: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}`, { projectId }),
  candidates: (runId: string, projectId?: string, state?: string, scopeId?: string) =>
    masterFetch(`/runs/${enc(runId)}/candidates` + pageQuery({ state, scope_id: scopeId, limit: 100 }), { projectId }),
  stageCandidates: (runId: string, expectedRevision: number, expressions: string[], scopeIds: string[], projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/candidates`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, expressions, scope_ids: scopeIds },
    }),
  importHistory: (runId: string, expectedRevision: number, sources: MasterSourceSelector[], dryRun: boolean, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/imports`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, sources, dry_run: dryRun },
    }),
  evaluations: (runId: string, projectId?: string, candidateId?: string, scopeId?: string) =>
    masterFetch(`/runs/${enc(runId)}/evaluations` + pageQuery({ candidate_id: candidateId, scope_id: scopeId, limit: 100 }), { projectId }),
  terms: (runId: string, projectId?: string, candidateId?: string) =>
    masterFetch(`/runs/${enc(runId)}/terms` + pageQuery({ candidate_id: candidateId, limit: 100 }), { projectId }),
  lineage: (runId: string, candidateId: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/lineage` + pageQuery({ candidate_id: candidateId, limit: 100 }), { projectId }),
  rounds: (runId: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/rounds` + pageQuery({ limit: 100 }), { projectId }),
  evidence: (runId: string, projectId?: string, evaluationId?: string) =>
    masterFetch(`/runs/${enc(runId)}/evidence` + pageQuery({ evaluation_id: evaluationId, limit: 100 }), { projectId }),
  feed: (
    runId: string,
    expectedRevision: number,
    scopeIds: string[],
    datasetIds: string[],
    fieldIds: string[],
    preview: boolean,
    projectId?: string,
  ) =>
    masterFetch(`/runs/${enc(runId)}/feed`, {
      method: "POST",
      projectId,
      body: {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        scope_ids: scopeIds,
        dataset_ids: datasetIds,
        field_ids: fieldIds,
        preview,
      },
    }),
  preflight: (runId: string, selection: MasterSelection, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/preflight`, {
      method: "POST",
      projectId,
      body: selection,
    }),
  quote: (runId: string, expectedRevision: number, selection: MasterSelection, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/quotes`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, selection },
    }),
  start: (runId: string, expectedRevision: number, quoteId: string, seal: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/start`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, quote_id: quoteId, seal },
    }),
  pause: (runId: string, expectedRevision: number, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/pause`, {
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
    masterFetch(`/runs/${enc(runId)}/resume`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, ...(quote ?? {}) },
    }),
  stop: (runId: string, expectedRevision: number, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/stop`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision },
    }),
  switchStrategy: (
    runId: string,
    expectedRevision: number,
    strategyId: StrategyId,
    params: Row,
    seed: number,
    termIds: string[],
    reason: string,
    projectId?: string,
  ) =>
    masterFetch(`/runs/${enc(runId)}/switch-strategy`, {
      method: "POST",
      projectId,
      body: {
        request_id: crypto.randomUUID(),
        expected_revision: expectedRevision,
        strategy_id: strategyId,
        params,
        seed,
        term_ids: termIds,
        reason,
      },
    }),
  reconcile: (runId: string, expectedRevision: number, receiptId: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/reconcile`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, receipt_id: receiptId },
    }),
  verify: (runId: string, expectedRevision: number, quoteId: string, seal: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/verify`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, quote_id: quoteId, seal },
    }),
  catalogRefresh: (runId: string, expectedRevision: number, quoteId: string, seal: string, projectId?: string) =>
    masterFetch(`/runs/${enc(runId)}/catalog-refresh`, {
      method: "POST",
      projectId,
      body: { request_id: crypto.randomUUID(), expected_revision: expectedRevision, quote_id: quoteId, seal },
    }),
};
