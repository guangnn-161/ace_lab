# Draft a dashboard

Use when the researcher needs a recurring operational or research card on top of the built-in Command Center. Require a reviewed project script under `scripts/`, sample stdout, dated source, and refresh cadence.

1. Call `ace_lab_lab_overview` and `ace_lab_get_project({})` to avoid duplicating metrics already shown in Command Center v2 (Regular/Super fleets, regional pass rates, track counts, approvals). Check [the card contract](references/watch-contract-and-blocks.md).
2. With proposal permission, queue a watch using `ace_lab_propose_watch` (`watch_id`, `title`, `script`, `schedule`, `idempotency_key`). Wait for human approval and a verified `ok` run.
3. Queue dashboard blocks via `ace_lab_dashboard_draft` (`slug`, `title`, `blocks`, `idempotency_key`). Record `pending_write_id`, `draft_key`, and status.
4. Always surface `as_of` dates and mark stale exports explicitly rather than presenting yesterday's snapshot as live. In read-only mode return both drafts as text.
