# Record a research decision

Use after a study, engine rotation, or gate review. Require exact run IDs, dated `(region, delay, universe, track)` settings, metrics, failed variants, and prior notes.

1. Call `ace_lab_lab_overview` and `ace_lab_list_notes({"limit":20})`; read related notes with `ace_lab_read_note` so updates trace cleanly to the prior hypothesis version.
2. Follow [the journal format](references/journal-and-memory-format.md). Separate **dated empirical observations** (one study/region/track) from **reusable lessons** — never generalize a single decay win into a universal rule.
3. With proposal permission, send separate idempotent drafts to `ace_lab_propose_note` and `ace_lab_propose_memory`. Record each `pending_write_id`, `status`, and `deduplicated` flag.
4. Keep failed cores, rejected SuperAlpha selections, and unresolved conflicts visible so future agents do not repeat dead ends. In read-only mode return text only.
