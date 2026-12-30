# WebView Safety & Token-Budget Rules

- **Never use Chrome DevTools**: For ACE Lab's embedded WebView tabs, always use `ace_lab_webview_*` tools. Do not ask the user for Chrome DevTools permissions.
- **ZERO auto-submit**: Never click `Submit`, `Confirm`, `Approve Submission`, `Delete Alpha`, or any irreversible BRAIN button inside WebView Lab. Only a human submits alphas.
- **No credential handling**: Never type passwords, 2FA/biometric codes, API keys, or session tokens into WebView forms. If a login wall or biometric prompt appears, pause and ask the human to sign in manually.
- **Respect Agent Control mode**: Check `ace_lab_webview_list` output. If `Agent Control` denies interactive actions, remain strictly read-only (`inspect` / `screenshot` only).
- **Token-budget discipline**: Start with `max_text_chars: 3000`–`5000`; narrow down via scrolling or specific tabs rather than dumping entire pages repeatedly; call `ace_lab_webview_screenshot` only when visual confirmation is genuinely needed.
