# Embedded WebView Lab Research Playbook

Use ACE Lab's native `ace_lab_webview_*` tools to inspect live WorldQuant BRAIN pages (Competitions, Data Catalog underutilized fields, Community/Forum posts, Alpha detail views, and documentation). Follow [WebView safety rules](references/webview-safety.md) strictly.

1. Call `ace_lab_webview_list({})` first to see open tabs, URLs, titles, and the current desktop `Agent Control` mode.
2. Prefer **read-first inspection** with `ace_lab_webview_inspect({"tab_id":"...","max_text_chars":4000})` to extract structured text and element `ref` handles (`e1`, `e2`, ...) cheaply without bloated images.
3. Call `ace_lab_webview_screenshot({"tab_id":"..."})` only when layout, charts, PnL curves, or visual tables cannot be interpreted from text inspection.
4. Use `ace_lab_webview_open({"url":"...","activate":true})` only for safe read/research URLs (docs, competition rules, dataset pages, alpha detail pages) when permitted by the current thread ceiling.
5. Use `ace_lab_webview_act` only when desktop `Agent Control` permits interaction (e.g., scrolling, clicking safe navigation tabs, paging tables). Check element labels carefully before every click.
6. Summarize findings cleanly with page title, URL, capture date, and actionable research implications — then hand off alpha design to `wqb-data-discovery` / `wqb-master-regular` / `wqb-master-super`.
