# Split patterns and merge checklist

Example grant: max_workers 2, allowed_agents includes mock-acp, optional verifier_agent_id mock-acp. Use these offline adapter IDs only with that grant. Source C21 dated 2025-03-31 covers USA TOP3000 Delay 1.

**Sequential review** runs briefs in order. Both must have their inputs in advance. If the second needs a new artifact from the first, review that result before requesting another split.

```json
{"mode":"sequential","parts":[{"title":"Scope","agent_id":"mock-acp","brief":"Compare C21 universe to S4. Own the scope table."},{"title":"Timing","agent_id":"mock-acp","brief":"Audit C21 release dates against S4. Own the lag table."}]}
```

**Parallel review** assigns disjoint outputs. Supply the following to `ace_lab_split` only when the verifier is allowed.

```json
{"mode":"parallel","parts":[{"title":"Fields","agent_id":"mock-acp","brief":"Check C21 units only."},{"title":"Sample","agent_id":"mock-acp","brief":"Count eligible C21 rows only."}],"verifier_agent_id":"mock-acp"}
```

The verifier is a separate read-only critic. Merge only after checking run state, both child IDs, common data revision, units, denominators and dissent. If 30 rows lack timestamps, reconcile 980 populated with 950 usable. Keep unresolved claims open.
