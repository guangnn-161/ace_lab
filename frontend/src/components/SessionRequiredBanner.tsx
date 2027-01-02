import { createContext, useContext, useEffect, useRef, useState } from "react";
import { describe } from "../lib/api";
import { SubmissionStatus } from "../lib/submission";
import { StudioError, studioFetch } from "../lib/studioApi";

export const SessionContext = createContext({ signIn: () => {}, revision: 0 });

export function SessionRequiredBanner({ error, retry }: { error: unknown; retry?: () => void }) {
  const { signIn, revision } = useContext(SessionContext);
  const submitStatus = useContext(SubmissionStatus);
  const code = error instanceof StudioError ? error.code : "";
  const waitingAuth = code === "WAITING_AUTH";
  const canRecover = waitingAuth && !!retry;
  const attempted = useRef<number>();
  const latestRetry = useRef(retry);
  const [recovering, setRecovering] = useState(false);
  useEffect(() => { latestRetry.current = retry; }, [retry]);
  useEffect(() => {
    if (!canRecover || attempted.current === revision) {
      setRecovering(false);
      return;
    }
    let active = true;
    setRecovering(true);
    async function recover() {
      // Let StrictMode clean up its first effect before claiming this generation.
      await Promise.resolve();
      if (!active || attempted.current === revision) return;
      attempted.current = revision;
      try {
        const status = await studioFetch<{ ok?: boolean; state?: string }>("session/status");
        if (!active || !status.ok || status.state !== "valid") return;
        await studioFetch("data/options?refresh=true");
        if (active) await latestRetry.current?.();
      } catch {
        // Leave manual recovery available. Never replay a write or start a retry loop.
      } finally {
        if (active) setRecovering(false);
      }
    }
    void recover();
    return () => { active = false; };
  }, [canRecover, revision]);
  const [checking, setChecking] = useState(false);
  const [refreshingOptions, setRefreshingOptions] = useState(false);
  const [recovered, setRecovered] = useState<unknown>();
  if (!error) return null;
  if (canRecover && (recovering || attempted.current !== revision))
    return <p role="status">Syncing account scope…</p>;
  if (recovered === error) return <p role="status">Quant engine reconnected. Check the operation before retrying.</p>;
  // Check connectivity without replaying a write that may have succeeded before a timeout.
  async function probe() {
    setChecking(true);
    try { await studioFetch("meta/info"); setRecovered(error); }
    catch { setRecovered(undefined); }
    finally { setChecking(false); }
  }
  async function refreshOptions() {
    setRefreshingOptions(true);
    try {
      await studioFetch("data/options?refresh=true");
      retry?.();
    } catch {
      signIn();
    } finally {
      setRefreshingOptions(false);
    }
  }
  const detail = describe(error);
  const regionRequired = code === "AUTH_REQUIRED" && /verified selection|region/i.test(detail);
  const session = !regionRequired && !waitingAuth && (code === "SESSION_REQUIRED" || code === "SCOPE_UNAVAILABLE" ||
    /BRAIN session (?:has |is )?(?:expired|required|invalid|missing)|expired BRAIN session/i.test(detail));
  const message = waitingAuth ? "Account scope or BRAIN session needs refresh — refresh account options (0 sim spend) or sign in to BRAIN."
    : regionRequired ? "A verified region selection is required before reading this report."
    : session ? "BRAIN session required — Sign in to unlock live catalog & simulation"
    : code === "studio_offline" ? "Quant engine offline"
    : code.toLowerCase() === "zero_auto_submit" ? `Submission blocked for this action. ${submitStatus}. Check Approvals.` : detail;
  return <div role={regionRequired ? "status" : "alert"} className="notice row wrap">
    <span className="grow">{message}</span>
    {waitingAuth ? <>
      <button type="button" disabled={refreshingOptions} onClick={() => void refreshOptions()}>
        {refreshingOptions ? "Refreshing…" : "Refresh Account Options (0 Spend)"}
      </button>
      <button type="button" onClick={signIn}>Sign in to BRAIN</button>
    </> : session ? <button type="button" onClick={signIn}>Sign in to BRAIN</button>
      : (retry || code === "studio_offline") && <button type="button" disabled={checking} onClick={retry ?? probe}>
        {checking ? "Checking…" : "Retry"}</button>}
  </div>;
}
