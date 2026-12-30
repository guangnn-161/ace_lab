import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { patch, post, useAction, useEvents, useResource } from "../../lib/api";
import type { Message, Persona, Status, Telemetry, Thread } from "../../lib/types";

import { MessageContent } from "./MessageContent";
import { ModelPicker, type ModelSelection } from "./ModelPicker";

type DraftProps = {
  onSendToAlphaLab?: (expr: string) => void;
  prefillDraft?: { id: number; text: string } | null;
};
type Props = DraftProps & { pid: string; status?: Status; active?: Thread; select: (thread?: Thread) => void; revision: number };

function Conversation({ thread, agents, refresh, revision, onSendToAlphaLab, prefillDraft, consumed }: DraftProps & {
  consumed: React.MutableRefObject<number | undefined>;
  thread: Thread; agents: string[]; refresh: () => void; revision: number;
}) {
  const path = "/threads/" + thread.id;
  const messages = useResource<Message[]>(path + "/messages", revision);
  const telemetry = useResource<Telemetry>(path + "/telemetry", revision);
  const [draft, setDraft] = useState("");
  const [stream, setStream] = useState("");
  const [pending, setPending] = useState("");
  const editor = useRef<HTMLTextAreaElement>(null);
  const [splitOpen, setSplitOpen] = useState(false);
  const [split, setSplit] = useState("");
  const [running, setRunning] = useState(thread.status === "running");
  const bottom = useRef<HTMLDivElement>(null);
  const { run, busy, error } = useAction();
  const cancel = useAction();
  const [dismissedError, setDismissedError] = useState("");
  const errorKey = thread.id + "|" + thread.last_error;
  const liveError = error || cancel.error || messages.error || telemetry.error;
  const tokens = telemetry.data?.turn_tokens ?? [];
  const total = (field: "input_tokens" | "output_tokens" | "cache_read_tokens") =>
    tokens.reduce((sum, turn) => sum + turn[field], 0).toLocaleString();
  const log = messages.data?.filter(m => m.kind !== "thinking");
  const showPending = pending && log?.at(-1)?.content !== pending;

  useEffect(() => {
    if (!prefillDraft || consumed.current === prefillDraft.id) return;
    consumed.current = prefillDraft.id;
    setDraft(prefillDraft.text);
    editor.current?.focus();
  }, [prefillDraft, consumed]);
  useLayoutEffect(() => {
    const node = editor.current!;
    node.style.height = "auto";
    node.style.height = node.scrollHeight + "px";
  }, [draft]);
  useEffect(() => { setRunning(thread.status === "running"); }, [thread.status]);
  useEffect(() => {
    const container = bottom.current?.parentElement;
    if (container) container.scrollTop = container.scrollHeight;
  }, [messages.data, stream, pending]);
  useEvents(e => {
    if (e.thread_id !== thread.id) return;
    if (e.event === "thread.delta") {
      const { sessionUpdate, content } = e.data;
      if (["message_chunk", "agent_message_chunk"].includes(sessionUpdate)) {
        const text = typeof content === "string" ? content : content?.text;
        if (text) setStream(prev => prev + text);
      }
    } else if (e.event === "thread.status") {
      const active = e.data.status === "running";
      setRunning(active);
      if (!active) {
        setStream("");
        setPending("");
        messages.refresh();
        telemetry.refresh();
        refresh();
      }
    }
  });

  const groups: Message[][] = [];
  for (const message of log ?? []) {
    const last = groups.at(-1);
    if (message.role === "tool" && last?.[0].role === "tool") last.push(message);
    else groups.push([message]);
  }

  return <>
    <div className="messages" role="log">
      {!log?.length && !pending && <div className="stack" style={{ gap: 8 }}>
        <p style={{ margin: 0 }}>Start with a question or pick a quick workflow:</p>
        <div className="row wrap" style={{ gap: 6 }}>
          {[
            ["Executive Brief", "Call ace_lab_lab_overview and summarize the project, BRAIN session, active Regular/SuperAlpha runs, pending approvals, and next highest-ROI step."],
            ["Setup Master Regular", "Load wqb-master-regular playbook and payload recipes, inspect ace_lab_master_runs, and draft a Regular or Power Pool run plan for my review (0 spend)."],
            ["Setup SuperAlpha", "Load wqb-master-super playbook, call ace_lab_super_vocab, validate starter SELECTION/COMBO expressions offline, and propose a draft run (0 spend)."],
            ["Screen Virgin Fields", "Load wqb-data-discovery playbook, check ace_lab_studio_context and screen underutilized / virgin fields with good coverage."],
          ].map(([label, prompt]) => <button key={label} type="button" className="quiet"
            style={{ fontSize: 12, padding: "4px 8px", border: "1px solid var(--border, rgba(128,128,128,0.3))", borderRadius: 6 }}
            onClick={() => { setDraft(prompt); editor.current?.focus(); }}>{label}</button>)}
        </div>
      </div>}
      {groups.map(group => {
        const m = group[0];
        if (m.role === "tool") return <details key={m.id} className="tool-trace">
          <summary>{group.length} tool {group.length === 1 ? "message" : "messages"}</summary>
          {group.map(step => <pre key={step.id}>{step.content}</pre>)}
        </details>;
        if (m.kind === "handoff") return <MessageContent key={m.id} kind={m.kind} content={m.content} />;
        return <article key={m.id} className={m.role}>
          <div className="row"><small className="grow">{m.role}</small><time>{m.created_at.slice(11, 19)}</time></div>
          <MessageContent content={m.content} onSendToAlphaLab={onSendToAlphaLab} />
        </article>;
      })}
      {showPending && <article className="user"><small>You</small><MessageContent content={pending} /></article>}
      {(stream || running) && <article><small>Assistant</small>
        <MessageContent content={stream || "Working…"} onSendToAlphaLab={onSendToAlphaLab} />
      </article>}
      <div ref={bottom} />
    </div>
    <div className="composer stack">
      <div role="alert">{liveError}</div>
      {!liveError && thread.last_error && dismissedError !== errorKey && <div className="thread-error row">
        <span title={thread.last_error}>{thread.last_error}</span>
        <button type="button" className="quiet" aria-label="Dismiss previous error" onClick={() => setDismissedError(errorKey)}>×</button>
      </div>}
      {thread.access === "read_write" && <div hidden={!splitOpen} className="split-form">
        <form className="stack" onSubmit={e => {
          e.preventDefault();
          const values = new FormData(e.currentTarget);
          const parts = String(values.get("briefs")).split("\n").map(s => s.trim()).filter(Boolean)
            .map((brief, i) => ({ title: "Part " + (i + 1), brief }));
          setSplit("");
          void run(async () => {
            const result = await post<{ state: string }>(path + "/split", {
              mode: values.get("mode"), parts, verifier_agent_id: values.get("verifier") || null,
            });
            setSplit("Split " + result.state);
            refresh();
          });
        }}>
          <textarea required aria-label="Worker briefs" name="briefs" placeholder="One worker brief per line" />
          <div className="row"><select aria-label="Mode" name="mode"><option>parallel</option><option>sequential</option></select>
            <select name="verifier" aria-label="Verifier" className="grow"><option value="">No verifier</option>
              {agents.map(a => <option key={a}>{a}</option>)}</select></div>
          <button disabled={busy || running}>Run split</button>
          {split && <output>{split}</output>}
        </form>
      </div>}
      <form className="compose-form" onSubmit={e => {
        e.preventDefault();
        if (!draft.trim() || busy || running) return;
        const content = draft;
        setPending(content);
        setDraft("");
        setRunning(true);
        void run(async () => {
          try { await post(path + "/messages", { content }); }
          catch (e) { setDraft(content); throw e; }
          finally {
            setPending(""); setStream(""); setRunning(false);
            messages.refresh(); telemetry.refresh(); refresh();
          }
        });
      }}>
        <textarea ref={editor} rows={1} aria-label="Message" value={draft} placeholder="Message the assistant…" onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }} />
        <div className="composer-tools row wrap">
          <ModelPicker value={thread} disabled={running || busy} onSelect={choice => run(async () => {
            await patch<Thread>(path + "/model", choice);
            messages.refresh();
            refresh();
          })} />
          {thread.access === "read_write" && <button type="button" className="split-toggle"
            aria-pressed={splitOpen} aria-label="Split & Verify" title="Split & Verify" onClick={() => setSplitOpen(!splitOpen)}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
              <path d="M12 21v-6q0-4-4-4H5V4m-3 3 3-3 3 3m4 8q0-4 4-4h3V4m-3 3 3-3 3 3" />
            </svg>
          </button>}
          {running && <button type="button" className="stop" disabled={cancel.busy} onClick={() => cancel.run(async () => {
            await post(path + "/cancel"); refresh();
          })}>Stop</button>}
          <button className="primary send" aria-label="Send" title="Send (Enter)" disabled={!draft.trim() || running || busy}>↑</button>
          <div className="telemetry" title={"Cached tokens: " + total("cache_read_tokens")}>
            <span>In {total("input_tokens")}</span><span>Out {total("output_tokens")}</span>
            <span>Tools {telemetry.data?.tool_calls.length ?? 0}</span>
          </div>
        </div>
      </form>
    </div>
  </>;
}

export function ThreadPanel({ pid, status, active, select, revision, onSendToAlphaLab, prefillDraft }: Props) {
  const path = "/projects/" + pid + "/threads";
  const threads = useResource<Thread[]>(path, revision);
  const personas = useResource<Persona[]>("/personas");
  const [creating, setCreating] = useState(false);
  const consumed = useRef<number>();
  const [model, setModel] = useState<ModelSelection>();
  const [persona, setPersona] = useState("");
  const { run, error, busy } = useAction();
  const readOnly = persona === "critic" || personas.data?.find(p => p.id === persona)?.access === "read";
  const agents = Object.keys(status?.adapters ?? {});
  const current = threads.data?.find(t => t.id === active?.id) ?? active ?? threads.data?.[0];
  useEffect(() => { if (current !== active) select(current); }, [current, active, select]);

  return <div className="thread">
    <div className="row thread-picker">
      <select className="grow" aria-label="Thread" value={current?.id ?? ""} onChange={e => {
        select(threads.data?.find(t => t.id === e.target.value));
        setCreating(false);
      }}>
        {!current && <option>No threads</option>}
        {threads.data?.map(t => <option key={t.id} value={t.id}>{t.parent_thread_id ? "↳ " : ""}{t.title}</option>)}
      </select>
      {current && !creating && <span className={"badge thread-provider" + (current.access === "read" ? " warn" : "")}
        title={current.agent_id + " · " + (current.persona_id ?? "Default")}>
        {current.access === "read" ? "Read-only · " : ""}{current.agent_id}
      </span>}
      {current && <button onClick={() => setCreating(!creating)}>{creating ? "Cancel" : "+ New"}</button>}
    </div>
    <div role="alert">{error || threads.error || personas.error}</div>
    {(creating || !current) ? <form className="rail-content stack" onSubmit={e => {
      e.preventDefault();
      const data = new FormData(e.currentTarget);
      void run(async () => {
        const thread = await post<Thread>(path, {
          title: data.get("title"), task_type: data.get("task") || null, persona_id: persona || null,
          ...model,
          split_grant: !readOnly && data.get("workers") ? { max_workers: Number(data.get("workers")) } : null,
        });
        setModel(undefined);
        select(thread);
        threads.refresh();
        setCreating(false);
      });
    }}>
      <h2>Start a thread</h2>
      <label>Title<input name="title" required maxLength={160} placeholder="Research question" /></label>
      <label>Task route<select name="task">
        <option value="">Default route</option>
        {Object.entries(status?.routing.tasks ?? {}).map(([task, route]) =>
          <option key={task} value={task}>{task} · {route.agent}</option>)}
      </select></label>
      <div className="row wrap">
        <ModelPicker compact value={model} disabled={busy} onSelect={setModel} />
        {model && <button type="button" onClick={() => setModel(undefined)}>Use task route</button>}
      </div>
      <label>Persona<select value={persona} onChange={e => setPersona(e.target.value)}>
        <option value="">Default</option>
        {personas.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
      </select></label>
      {readOnly ? <span className="badge warn">🔒 READ-ONLY</span> :
        <label>Split grant · optional<input type="number" min={1} max={8} name="workers" placeholder="Worker limit (1–8)" /></label>}
      <button className="primary" disabled={busy}>Create thread</button>
    </form> : <Conversation key={current.id} thread={current} agents={agents}
      consumed={consumed} prefillDraft={prefillDraft} onSendToAlphaLab={onSendToAlphaLab}
      refresh={threads.refresh} revision={revision} />}
  </div>;
}
