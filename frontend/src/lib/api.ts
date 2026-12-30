import { useCallback, useEffect, useRef, useState } from "react";
import type { ApiError, LabEvent } from "./types";

export class RequestError extends Error {
  constructor(readonly envelope: ApiError) {
    const { code, message, hint } = envelope.error;
    super([code, message, hint].filter(Boolean).join(" · "));
  }
}

export async function api<T>(path: string, method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE" = "GET", body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch("/api/v1" + path, {
      method,
      ...(body !== undefined && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch {
    throw new RequestError({ error: { code: "offline", message: "Cannot reach ACE Lab. Check the backend." } });
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    throw new RequestError(data?.error ? data : {
      error: { code: "http_" + response.status, message: "Unexpected backend response" },
    });
  }
  return data;
}

export const post = <T = unknown>(path: string, body?: unknown) => api<T>(path, "POST", body);
export const patch = <T = unknown>(path: string, body?: unknown) => api<T>(path, "PATCH", body);
export const del = <T = unknown>(path: string) => api<T>(path, "DELETE");
export const describe = (error: unknown) => error instanceof Error ? error.message : String(error);

// Keep the previous result on refresh, but never expose another project's or thread's data.
export function useResource<T>(path: string, revision = 0) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion(v => v + 1), []);
  useEffect(() => {
    if (!path) return;
    let current = true;
    api<T>(path).then(data => {
      if (current) setResult({ path, data });
    }, error => {
      if (current) setResult({ path, error: describe(error) });
    });
    return () => { current = false; };
  }, [path, revision, version]);
  return { ...(path === result?.path ? result : {}), refresh };
}

export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (e) { setError(describe(e)); }
    finally { setBusy(false); }
  }
  return { busy, error, run };
}

export type Connection = "connecting" | "live" | "reconnecting";
const listeners = new Set<(event: LabEvent) => void>();

export function useEvents(listener: (event: LabEvent) => void) {
  const latest = useRef(listener);
  latest.current = listener;
  useEffect(() => {
    const receive = (event: LabEvent) => latest.current(event);
    listeners.add(receive);
    return () => { listeners.delete(receive); };
  }, []);
}

export function connectEvents(status: (state: Connection) => void) {
  let socket: WebSocket, timer: number, disposed = false, delay = 250;
  const url = new URL("/ws/events", window.location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  function connect() {
    socket = new WebSocket(url);
    socket.onopen = () => { delay = 250; status("live"); };
    socket.onmessage = message => {
      let event: LabEvent;
      try { event = JSON.parse(message.data); } catch { return; }
      if (event?.event && event.data) listeners.forEach(receive => receive(event));
    };
    socket.onclose = () => {
      if (disposed) return;
      status("reconnecting");
      timer = window.setTimeout(connect, delay);
      delay = Math.min(delay * 2, 10000);
    };
  }
  connect();
  return () => { disposed = true; window.clearTimeout(timer); socket.close(); };
}
