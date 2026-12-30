/** Strict allowlist for opening links in the operating system's default browser. */
export function isSafeExternalUrl(raw: unknown): raw is string {
  if (typeof raw !== "string" || !raw || /[\x00-\x1f\x7f]/.test(raw)) return false;
  try {
    const parsed = new URL(raw);
    return (parsed.protocol === "https:" || parsed.protocol === "http:")
      && !!parsed.hostname
      && !parsed.username
      && !parsed.password;
  } catch {
    return false;
  }
}
