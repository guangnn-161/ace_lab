# WebView Safety & Token-Budget Rules

Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead.

- **Never use Chrome DevTools**: For ACE Lab's embedded WebView tabs, always use `ace_lab_webview_*` tools. Do not ask the user for Chrome DevTools permissions.
- Never click Submit, Confirm, Approve Submission, Delete Alpha or other irreversible controls in WebView, even with Bot Auto-Submit enabled.
- **No credential handling**: Never type passwords, 2FA/biometric codes, API keys, or session tokens into WebView forms. If a login wall or biometric prompt appears, pause and ask the human to sign in manually.
- **Respect Agent Control mode**: Check `ace_lab_webview_list` output. If `Agent Control` denies interactive actions, remain strictly read-only (`inspect` / `screenshot` only).
- **Token-budget discipline**: Start with `max_text_chars: 3000`–`5000`; narrow down via scrolling or specific tabs rather than dumping entire pages repeatedly; call `ace_lab_webview_screenshot` only when visual confirmation is genuinely needed.
