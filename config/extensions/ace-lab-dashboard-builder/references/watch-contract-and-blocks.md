# Watch contract and blocks

Example source: BRAIN field export C21, USA TOP3000 Delay 1, 2025-03-31. The reviewed script emits one UTF-8 JSON object on stdout.

```json
{"status":"ok","source":"C21 USA TOP3000 D1","as_of":"2025-03-31","cards":{"usable":{"value":95,"unit":"%","label":"950 of 1,000 instrument-days · March 31"}}}
```

The dashboard parser resolves the latest successful run of watch `coverage`. The part must equal the card key. Width is an integer from 1–12.

```toml
[[blocks]]
kind = "figure"
watch = "coverage"
part = "usable"
width = 6
```

For a failed refresh emit status `error`, an empty cards object, a source, valid ISO as_of and error_message. Use a source of 1–200 characters and finite numbers. Missing cards or no successful run produce a block error. Compare the latest success date with the expected cutoff because an older good result can remain visible.
