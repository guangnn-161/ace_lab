import { useEffect, useMemo, useRef, useState } from "react";
import { useEvents } from "./api";
import { getStudioContext, isStudioContext, putStudioContext } from "./studioApi";
import type { StudioContext } from "./types";

export type UpdateContext = (change: (ctx: StudioContext) => Partial<StudioContext>) => Promise<boolean>;

export function useStudioContext(pid: string, live: boolean) {
  const project = useMemo(() => ({ pid, version: 0, value: undefined as StudioContext | undefined }), [pid]);
  const current = useRef(project);
  current.current = project;
  const queue = useRef(Promise.resolve());
  const [state, setState] = useState<{ project: typeof project; ctx?: StudioContext; error?: unknown }>();
  const [revision, retry] = useState(0);

  function receive(ctx: StudioContext) {
    if (current.current !== project) return;
    project.version++;
    project.value = ctx;
    setState({ project, ctx });
  }
  useEvents(event => {
    if (event.event === "studio.context" && event.project_id === pid && isStudioContext(event.data)) receive(event.data);
  });
  useEffect(() => {
    if (!pid) return;
    let active = true;
    const version = project.version;
    queue.current.then(() => getStudioContext(pid)).then(ctx => {
      if (active && project.version === version) receive(ctx);
    }, error => {
      if (active && project.version === version) setState({ project, ctx: project.value, error });
    });
    return () => { active = false; };
  }, [project, live, revision]);

  // Apply each edit to the latest acknowledged or broadcast context, including agent drafts.
  const update: UpdateContext = change => {
    const task = queue.current.then(async () => {
      if (project !== current.current || !project.value) return false;
      const version = project.version;
      const next = { ...project.value, ...change(project.value) };
      if (next.draft_expressions.length > 200) throw new Error("Remove a draft before staging more than 200.");
      const saved = await putStudioContext(pid, next);
      if (project !== current.current) return false;
      if (project.version === version) receive(saved);
      return true;
    }).catch((error: unknown) => {
      if (current.current === project) setState({ project, ctx: project.value, error });
      return false;
    });
    queue.current = task.then(() => undefined);
    return task;
  };
  return { ...(state?.project === project ? state : {}), update, retry: () => retry(n => n + 1) };
}
