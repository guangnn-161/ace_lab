# Embedded WebView Lab Research Playbook

Use embedded WebView ONLY for BRAIN Community/forum, official announcements/rules/documentation, current official Themes/competitions unavailable through local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha DB, Studio, Master Regular, and Master Super MCP tools instead. Follow [WebView safety rules](references/webview-safety.md).

1. Call `ace_lab_webview_list({})` first to see open tabs, URLs, titles, and the current desktop `Agent Control` mode.
2. Prefer **read-first inspection** with `ace_lab_webview_inspect({"tab_id":"...","max_text_chars":4000})` to extract structured text and element `ref` handles (`e1`, `e2`, ...) cheaply without bloated images.
3. Use `ace_lab_webview_screenshot` only for permitted public material that text inspection cannot capture. Never capture sign-in or verification screens.
4. Use `ace_lab_webview_open` only for permitted pages. Hand authentication to the human.
5. Use `ace_lab_webview_act` only when desktop `Agent Control` permits interaction (e.g., scrolling, clicking safe navigation tabs, paging tables). Check element labels carefully before every click.
6. Cite the official page title and date. Return to local tools for research. Never submit or confirm via WebView.
