import { useState } from "react";
import { post, useAction, useResource } from "../../lib/api";
import type { ExportResult, Note, Project, Snapshot } from "../../lib/types";

type Props = {
  pid: string; projects: Project[]; select: (pid: string) => void; refresh: () => void;
  notesOnly: boolean; selection: string | null; onSelect: (slug: string | null) => void;
  revision: number;
};

export function ProjectsPanel({ pid, projects, select, refresh, notesOnly, selection, onSelect, revision }: Props) {
  const base = pid && "/projects/" + pid;
  const project = useResource<Project>(base, revision);
  const notes = useResource<Note[]>(base && base + "/notes", revision);
  const snapshots = useResource<Snapshot[]>(base && base + "/snapshots", revision);
  const note = useResource<{ content: string }>(selection && notesOnly ? base + "/notes/" + encodeURIComponent(selection) : "", revision);
  const [notice, setNotice] = useState("");
  const [creating, setCreating] = useState(false);
  const { run, error, busy } = useAction();

  function rollback(snapshot: Snapshot) {
    if (!window.confirm(`Restore ${snapshot.commit_sha.slice(0, 8)}? Current files will be replaced after a safety snapshot.`)) return;
    void run(async () => {
      const result = await post<{ changed_files: string[]; safety_snapshot_id: string }>(
        base + "/snapshots/" + snapshot.id + "/rollback");
      setNotice(`Restored ${result.changed_files.length} files · Safety snapshot ${result.safety_snapshot_id}`);
      onSelect(null);
      refresh();
    });
  }

  return <div className="stack">
    <header className="row">
      <div className="grow"><small>{notesOnly ? "Project history" : "Research environment"}</small>
        <h1>{notesOnly ? "Notes & Snapshots" : "Workspace"}</h1></div>
      {!notesOnly && pid && <button onClick={() => setCreating(!creating)}>{creating ? "Cancel" : "+ New project"}</button>}
      {pid && <button disabled={busy} onClick={() => run(async () => {
        const result = await post<ExportResult>(base + "/export");
        setNotice(`${result.archive_path} · ${result.excluded_files.length} excluded · ${result.scrubbed_patterns_count} scrubbed`);
      })}>Export clean ZIP</button>}
    </header>
    <div role="alert">{error || project.error || notes.error || snapshots.error || note.error}</div>
    {notice && <output>{notice}</output>}
    {!notesOnly && <>
      {(creating || !projects.length) && <form className="panel stack" onSubmit={event => {
        event.preventDefault();
        const values = Object.fromEntries(new FormData(event.currentTarget));
        void run(async () => {
          const created = await post<Project>("/projects", values);
          refresh();
          select(created.id);
          setCreating(false);
        });
      }}>
        <h2>{pid ? "New project" : "Create your first project"}</h2>
        <p>Keep scripts, notes, reports and checkpoints together in a local workspace.</p>
        <div className="row wrap">
          <input className="grow" aria-label="Project name" name="name" required maxLength={120} placeholder="Project name" />
          <select aria-label="Research type" name="research_type">
            {["general", "alpha", "market", "workflow"].map(t => <option key={t}>{t}</option>)}
          </select>
          <button className="primary" disabled={busy}>Create project</button>
        </div>
      </form>}
      {project.data && <section className="panel stack">
        <div className="row"><h2 className="grow">{project.data.name}</h2><span className="badge">{project.data.research_type}</span></div>
        <code>{project.data.workspace_path}</code>
        <div className="metrics">{Object.entries(project.data.directories ?? {}).map(([name, count]) =>
          <div key={name}><small>{name}</small><strong>{count}</strong></div>)}</div>
      </section>}
      {!!projects.length && <section className="panel">
        <h2>Projects <span className="count">{projects.length}</span></h2>
        {projects.map(p => <button className="list-row" key={p.id} aria-pressed={p.id === pid} onClick={() => select(p.id)}>
          <b className="grow">{p.name}</b><span>{p.research_type}</span><time>{p.created_at.slice(0, 10)}</time>
        </button>)}
      </section>}
    </>}
    {notesOnly && <section className="panel">
      <h2>Project notes</h2>
      <div className="split">
        <div>{notes.data?.map(n => <button className="list-row" key={n.slug} aria-pressed={n.slug === selection}
          onClick={() => onSelect(n.slug)}>{n.slug}.md</button>)}
          {!notes.data?.length && <p>No Markdown notes yet.</p>}</div>
        <pre>{note.data?.content ?? "Select a note to read it here."}</pre>
      </div>
    </section>}
    {pid && <section className="panel">
      <div className="row"><h2 className="grow">Snapshots</h2>
        <button disabled={busy} onClick={() => run(async () => {
          await post(base + "/snapshots");
          snapshots.refresh();
          setNotice("Manual snapshot created.");
        })}>+ Manual snapshot</button>
      </div>
      {snapshots.data?.map(s => <div key={s.id} className="row line wrap">
        <code>{s.commit_sha.slice(0, 8)}</code><span className="grow">{s.phase}</span>
        <time>{new Date(s.created_at).toLocaleString()}</time>
        <button disabled={busy} onClick={() => rollback(s)}>Rollback</button>
      </div>)}
      {!snapshots.data?.length && <p>Create a checkpoint before changing project files.</p>}
    </section>}
  </div>;
}
