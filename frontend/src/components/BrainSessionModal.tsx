import { useEffect, useRef, useState } from "react";
import { desktop } from "../lib/desktop";
import { num, object, str, StudioError, studioPost, type Row } from "../lib/studioApi";
import { Feedback, useStudio } from "../features/quant/shared";
import { SessionRequiredBanner } from "./SessionRequiredBanner";

function isAllowedVerificationUrl(raw: string): boolean {
  if (!raw || /[\x00-\x1f\x7f]/.test(raw)) return false;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password) return false;
    const host = parsed.hostname.toLowerCase();
    if (host === "api.worldquantbrain.com" && parsed.pathname.startsWith("/authentication/")) return true;
    return host === "worldquantbrain.com" || host.endsWith(".worldquantbrain.com")
      || host === "withpersona.com" || host.endsWith(".withpersona.com");
  } catch {
    return false;
  }
}

export function BrainSessionModal({ close, connected }: { close: () => void; connected: () => void }) {
  const session = useStudio("session/status?passive=true");
  const login = useStudio("settings/login/status");
  const loginData = object(login.data);
  const saved = loginData.credentials_saved === true;
  const emailHint = str(loginData.saved_email_hint);
  const scheme = str(loginData.storage_scheme);
  const [remember, setRemember] = useState(true);
  const [hasTyped, setHasTyped] = useState(false);
  const [challenge, setChallenge] = useState<Row>();
  const [jobRunning, setJobRunning] = useState(false);
  const [message, setMessage] = useState("");
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const form = useRef<HTMLFormElement>(null);
  const creds = useRef<{ email: string; password: string } | null>(null);
  const openedUrl = useRef("");
  const rawUrl = str(challenge?.url);
  const url = isAllowedVerificationUrl(rawUrl) ? rawUrl : "";
  const active = object(session.data).ok === true;

  async function openExternal(target: string) {
    if (!target) return;
    try {
      await desktop.shell.openExternal(target);
      setMessage("Opened verification link in your default browser. Finish verification there, then click Complete verification.");
    } catch {
      setError(new Error("Could not open your browser automatically. Use Copy link and open it manually."));
    }
  }

  useEffect(() => {
    if (url && openedUrl.current !== url) {
      openedUrl.current = url;
      void openExternal(url);
    }
  }, [url]);

  function clear() {
    form.current?.reset();
    setHasTyped(false);
    creds.current = null;
    openedUrl.current = "";
    setChallenge(undefined);
    setJobRunning(false);
    setCopied(false);
    setMessage("");
    setError(undefined);
  }

  function trackInput() {
    if (!form.current) return;
    const fields = new FormData(form.current);
    setHasTyped(Boolean(fields.get("email") || fields.get("password")));
  }

  async function forgetSaved() {
    setBusy(true);
    setError(undefined);
    setMessage("");
    try {
      await studioPost("settings/login/forget", {});
      login.refresh();
    } catch (e) {
      setError(e instanceof StudioError && e.code === "studio_offline" ? e : new Error("Could not forget saved credentials."));
    } finally { setBusy(false); }
  }

  async function authenticate(force = false) {
    if (busy || !form.current) return;
    const fields = new FormData(form.current);
    const emailInput = String(fields.get("email") ?? "").trim();
    const passwordInput = String(fields.get("password") ?? "");
    const email = force && creds.current ? creds.current.email : emailInput;
    const password = force && creds.current ? creds.current.password : passwordInput;
    if (!challenge && !force && (!saved || email || password) && (!email || !password)) {
      setMessage("Enter both email and password.");
      return;
    }
    if (!challenge) creds.current = email ? { email, password } : null;
    setBusy(true);
    setMessage("");
    setError(undefined);
    setCopied(false);
    form.current.reset();
    setHasTyped(false);
    try {
      const ticket = challenge && str(challenge.auth_id) && num(challenge.revision) !== undefined
        ? { auth_id: challenge.auth_id, revision: challenge.revision } : {};
      const beginBody: Record<string, unknown> = email ? { email, password, remember } : { remember };
      if (force) beginBody.force = true;
      const result = object(challenge
        ? await studioPost("settings/login/complete", ticket)
        : await studioPost("settings/login/begin", beginBody));
      if (!result.job_running) creds.current = null;
      if (result.state === "done") {
        clear();
        connected();
        close();
      } else if (result.state === "biometrics" || result.state === "pending") {
        setJobRunning(false);
        if (result.state === "biometrics") {
          setChallenge(result);
        }
        setMessage("Finish verification in your browser, then click Complete verification.");
      } else if (result.job_running) {
        setChallenge(undefined);
        setJobRunning(true);
        setMessage("A job is running. Re-signing in starts a new BRAIN session and cancels it.");
      } else {
        setChallenge(undefined);
        setJobRunning(false);
        setMessage("Sign-in failed or expired. Check your credentials and try again.");
      }
    } catch (e) {
      creds.current = null;
      setJobRunning(false);
      setError(e instanceof StudioError && e.code === "studio_offline" ? e : new Error("Unable to verify the BRAIN session."));
    } finally { setBusy(false); }
  }

  return <dialog aria-labelledby="brain-title" ref={el => { if (el && !el.open) el.showModal(); }} onClose={close}>
    <form className="stack" ref={form} onSubmit={e => { e.preventDefault(); void authenticate(false); }}>
      <h2 id="brain-title">BRAIN Session</h2>
      <Feedback resource={session} /><Feedback resource={login} />
      {active && <p className="pass">Signed in · {str(object(session.data).remaining_human) || "Active"}</p>}
      {!challenge ? <>
        <p>{saved ? "Leave both fields blank to use saved credentials." : "Sign in to unlock live catalog and simulation."}</p>
        {saved && <div className="row wrap">
          <span className="grow">Saved: {emailHint || "account"} ({scheme === "dpapi" ? "Windows DPAPI encrypted" : "local 0600"})</span>
          <button type="button" disabled={busy} onClick={() => void forgetSaved()}>Forget saved</button>
        </div>}
        <label>Email<input type="email" name="email" autoComplete="username" disabled={busy} onInput={trackInput} /></label>
        <label>Password<input type="password" name="password" autoComplete="current-password" disabled={busy} onInput={trackInput} /></label>
        <label className="row">
          <input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} disabled={busy} />
          <span>Remember credentials (encrypted locally)</span>
        </label>
      </> : url ? <div className="stack">
        <div className="row wrap">
          <button type="button" className="primary grow" onClick={() => void openExternal(url)}>Open BRAIN verification ↗</button>
          <button type="button" onClick={() => {
            void navigator.clipboard?.writeText(url).then(() => setCopied(true)).catch(() => setCopied(false));
          }}>{copied ? "Copied" : "Copy link"}</button>
        </div>
        <input readOnly aria-label="Verification URL" value={url} onFocus={e => e.currentTarget.select()} />
      </div> : <p className="warn">Verification challenge did not include a valid BRAIN URL.</p>}
      <SessionRequiredBanner error={error} retry={() => { session.refresh(); login.refresh(); setError(undefined); }} />
      {message && <p role="status" className="warn">{message}</p>}
      <div className="row wrap">
        <button type="button" onClick={close}>Close</button>
        <button type="button" disabled={busy} onClick={clear}>Clear</button>
        {jobRunning && !challenge && <button type="button" disabled={busy} onClick={() => void authenticate(true)}>Sign in anyway</button>}
        <button className="primary grow" disabled={busy}>
          {busy ? "Checking…" : challenge ? "Complete verification"
            : saved && !hasTyped ? "Sign in with saved credentials" : "Sign in to BRAIN"}
        </button>
      </div>
    </form>
  </dialog>;
}
