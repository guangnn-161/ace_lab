# Journal and memory format

Example registration reversal-v1 and BRAIN exports A17–A19, as of 2025-01-03. Verify USA TOP3000 Delay 1 settings and exact study dates from the exports.

**Dated observation** for `ace_lab_propose_note`

```json
{"title":"Reversal study review","slug":"reversal-review-v1","body":"2025-01-03 | USA TOP3000 Delay 1 | reversal-v1 | A17 to A18: decay 2 to 5 lowered turnover from 68% to 42%. Net spread rose from −1 to +2 bp. A19 failed at −2 bp. Study 2020–2023 only. Keep 2024 sealed pending stability review.","idempotency_key":"reversal-review-v1-note"}
```

**Reusable lesson** for `ace_lab_propose_memory`

```json
{"title":"Compare net results under fixed costs","lesson":"Compare one setting at a time with an unchanged cost model and dates. Record turnover alongside net spread.","rationale":"In reversal-review-v1, a lower concentration in A19 did not improve the objective. Decay remains sample dependent.","idempotency_key":"reversal-review-v1-memory"}
```

Pending approval does not establish that either record has been written. A substantive correction gets a new revision and key with a link to the old note.
