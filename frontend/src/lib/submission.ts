import { createContext } from "react";
import type { SubmissionBatch, SubmissionPolicy, SubmissionSelection } from "./types";

export function submissionStatus(policy?: SubmissionPolicy) {
  if (!policy) return "Submission policy unavailable";
  if (policy.bot_submit_global_locked) return "Globally Locked";
  if (!policy.bot_submit_effective_enabled) return "Human-only (Bot Auto-Submit OFF)";
  const cap = policy.daily_submit_cap;
  return "Bot Auto-Submit ON · " + (cap == null ? "batch cap applies" : `cap: ${cap}/day`);
}

export const SubmissionStatus = createContext(submissionStatus());

export function batchSelection(batch: Pick<SubmissionBatch, "selection" | "selected_alpha_ids">): SubmissionSelection[] {
  if (batch.selection?.length) return batch.selection;
  return (batch.selected_alpha_ids ?? []).map(alpha_id => ({ alpha_id, track: null }));
}

export function selectionLabel(items: SubmissionSelection[]) {
  return items.map(({ alpha_id, track }) => track ? `${alpha_id} (${track})` : alpha_id).join(", ");
}
