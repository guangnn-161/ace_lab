import { useState } from "react";
import { superApi } from "../../../lib/masterSuperApi";
import { num, object, type Row } from "../../../lib/studioApi";
import { Table, useTask } from "../shared";

type Props = {
  runId: string;
  revision: number;
  detail?: Row;
  manifests: Row[];
  projectId?: string;
  onRefresh: () => void;
};

const SAMPLE_MEMBERS = Array.from({ length: 10 }, (_, i) => ({
  id: `alpha_${i + 1}`,
  group: i < 4 ? "fundamental" : i < 7 ? "analyst" : "pv",
  weight: "0.10",
}));

export function SuperSourceLabPanel({ runId, revision, detail, manifests, projectId, onRefresh }: Props) {
  const task = useTask();
  const [studyKey, setStudyKey] = useState("cohort-usa-v1");
  const [selection, setSelection] = useState("own && turnover < 0.7");
  const [combo, setCombo] = useState("1");
  const [membersJson, setMembersJson] = useState(JSON.stringify(SAMPLE_MEMBERS, null, 2));
  const [notice, setNotice] = useState("");
  const scopes = Object.keys(object(detail?.scopes));

  return <div className="stack" style={{ gap: 12 }}>
    {notice && <output className="panel">{notice}</output>}
    {Boolean(task.error) && <div role="alert" className="panel">{String(task.error)}</div>}

    <section className="panel stack" style={{ gap: 10 }}>
      <div className="row wrap">
        <h2 className="grow" style={{ margin: 0 }}>Local Source Sensitivity Lab</h2>
        <span className="badge">0 BRAIN Spend · Local Declared Manifests</span>
      </div>
      <div className="row wrap" style={{ gap: 8 }}>
        <label className="stack" style={{ gap: 4 }}>
          <small>Study Key</small>
          <input value={studyKey} onChange={e => setStudyKey(e.target.value)} />
        </label>
        <label className="stack grow" style={{ gap: 4 }}>
          <small>Selection</small>
          <input value={selection} onChange={e => setSelection(e.target.value)} />
        </label>
        <label className="stack" style={{ gap: 4 }}>
          <small>Combo</small>
          <input value={combo} onChange={e => setCombo(e.target.value)} style={{ width: 120 }} />
        </label>
      </div>
      <label className="stack" style={{ gap: 4 }}>
        <small>Constituent Members JSON (&ge; 10 members, non-zero weights)</small>
        <textarea rows={6} value={membersJson} onChange={e => setMembersJson(e.target.value)} style={{ fontFamily: "monospace", fontSize: 12 }} />
      </label>
      <div>
        <button className="primary" disabled={task.busy || !runId || scopes.length === 0} onClick={() => void task.run(async () => {
          const members = JSON.parse(membersJson) as { id: string; group: string; weight: string }[];
          const res = await superApi.sourceManifest(runId, revision, {
            study_key: studyKey.trim(),
            as_of: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
            selection,
            combo,
            scope_id: scopes[0],
            members,
          }, projectId);
          setNotice(`Recorded manifest (${num(res.effective_groups)?.toFixed(2) ?? "—"} effective groups, largest share ${((num(res.largest_share) ?? 0) * 100).toFixed(1)}%).`);
          onRefresh();
        })}>Freeze / Compare Manifest (0 Spend)</button>
      </div>
    </section>

    <section className="panel stack" style={{ gap: 8 }}>
      <h3 style={{ margin: 0 }}>Recorded Manifests ({manifests.length})</h3>
      <Table data={manifests.map(m => ({
        ...m,
        eff: num(m.effective_groups)?.toFixed(2) ?? "—",
        share_pct: m.largest_share !== null && m.largest_share !== undefined ? `${(Number(m.largest_share) * 100).toFixed(1)}%` : "—",
        kind_lbl: m.baseline_flag ? "Baseline" : "Variant",
      }))}
        columns={{ study_key: "Study", kind_lbl: "Role", member_count: "Members", eff: "Eff. Groups", largest_group: "Largest Group", share_pct: "Share", as_of: "As of" }}
        empty="No local constituent manifests recorded yet." />
    </section>
  </div>;
}
