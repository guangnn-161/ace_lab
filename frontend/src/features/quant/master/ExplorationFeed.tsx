import { useState } from "react";
import { masterApi } from "../../../lib/masterRegularApi";
import { rows, str, type Row } from "../../../lib/studioApi";
import type { ResearchTrack, StudioContext } from "../../../lib/types";
import { Badge, display, Table, useTask } from "../shared";

export function ExplorationFeed({
  runId,
  revision,
  track,
  scopeIds,
  ctx,
  projectId,
  refresh,
}: {
  runId: string;
  revision: number;
  track: ResearchTrack;
  scopeIds: string[];
  ctx: StudioContext;
  projectId?: string;
  refresh: () => void;
}) {
  const task = useTask();
  const [virgin, setVirgin] = useState(false);
  const [untested, setUntested] = useState(false);
  const [excludeBlacklisted, setExcludeBlacklisted] = useState(true);
  const [sameDataset, setSameDataset] = useState(track === "ATOM");
  const [feedData, setFeedData] = useState<Row>();
  const [notice, setNotice] = useState("");

  function runFeed(preview: boolean) {
    void task.run(async () => {
      setNotice("");
      const res = await masterApi.feed(
        runId,
        revision,
        preview ? [] : scopeIds,
        preview ? [] : ctx.selected_datasets,
        preview ? [] : ctx.selected_fields,
        preview,
        projectId,
      );
      setFeedData(res);
      setNotice(
        preview
          ? "Local catalog preview loaded (0 external requests)."
          : "Selected fields bound to run seeds (0 external requests).",
      );
      if (!preview) refresh();
    });
  }

  const rawFields = rows(feedData?.fields);
  const filtered = rawFields.filter(f => {
    if (virgin && f.platform_virgin !== true && f.alphaCount !== 0) return false;
    if (untested && f.locally_untested !== true) return false;
    if (excludeBlacklisted && f.blacklisted === true) return false;
    return true;
  });
  const seedRows = rows(feedData?.seeds);
  const shownFields = filtered.slice(0, 100);
  const shownSeeds = seedRows.slice(0, 50);

  return <div className="stack">
    <section className="panel stack">
      <h2>Integrated Data Exploration Feeder</h2>
      <div className="row wrap">
        <button disabled={task.busy} onClick={() => runFeed(true)}>Preview Local Coverage (0 spend)</button>
        <button
          className="primary"
          disabled={task.busy || !scopeIds.length || !ctx.selected_fields.length}
          onClick={() => runFeed(false)}
        >
          Seed from Pinned Fields ({ctx.selected_fields.length})
        </button>
      </div>
      <div className="row wrap">
        <label className="row"><input type="checkbox" checked={virgin} onChange={e => setVirgin(e.target.checked)} /> Platform Virgin (alphaCount == 0)</label>
        <label className="row"><input type="checkbox" checked={untested} onChange={e => setUntested(e.target.checked)} /> Locally Untested</label>
        <label className="row"><input type="checkbox" checked={excludeBlacklisted} onChange={e => setExcludeBlacklisted(e.target.checked)} /> Exclude Blacklisted</label>
        <label className="row">
          <input
            type="checkbox"
            checked={track === "ATOM" ? true : sameDataset}
            disabled={track === "ATOM"}
            onChange={e => setSameDataset(e.target.checked)}
          />
          Same Dataset Only {track === "ATOM" && <Badge value="ATOM LOCK" />}
        </label>
      </div>
      {task.error !== undefined && <p className="warn" role="alert">{String(task.error instanceof Error ? task.error.message : task.error)}</p>}
      {notice && <output>{notice}</output>}
      {feedData && <>
        <small>Showing {shownFields.length} of {filtered.length} matching field(s) · {shownSeeds.length} of {seedRows.length} seed(s)</small>
        <Table
          data={shownFields}
          columns={{
            field_id: "Field",
            dataset_id: "Dataset",
            type: "Type",
            coverage: "Coverage",
            alphaCount: "Alphas",
          }}
          empty="No fields match the active novelty filters."
        />
        <Table
          data={shownSeeds}
          columns={{ candidate_id: "Seed ID", expression: "Expression", dataset_id: "Dataset" }}
          empty="No compatible field seeds matched."
        />
      </>}
    </section>
  </div>;
}
