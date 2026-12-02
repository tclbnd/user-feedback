# quartzplan

Zero-dependency Node.js (ESM) Quartz 6/7-field Cron parser and IANA timezone-aware schedule planner following Quartz `CronExpression` semantics.

## Layout

- `src/quartz.mjs`: Exports `parseCron`, `nextRuns`, `evaluateCase`, `CronError`.
- `bin/quartz-next.mjs`: CLI; `fixtures/`: JSON cases; `tests/test_quartz.mjs`: `node:test` suite.

## CLI & Input JSON

```bash
node bin/quartz-next.mjs fixtures/basic_utc.json [more_cases.json ...]
```

Each JSON file is an object with optional `name` (defaults to stem), `expression` (Quartz 6- or 7-field cron string), optional `timezone` (IANA name, default `"UTC"`), `after` (ISO-8601 timestamp string), and optional `count` (positive integer, default `5`).
Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Scheduling Contract

- Supports Quartz 6-field (`sec min hour dom month dow`) and 7-field (`+ year`, `1970-2299`) expressions with case-insensitive month (`JAN-DEC`) and day-of-week (`1=SUN..7=SAT`, `SUN-SAT`) names, lists, ranges (including wrap-around ranges except year), steps, `?` exclusivity (exactly one of DOM or DOW must be `?`), `L`, `L-n`, `nL`, `W`, `LW`, `L-nW`, and `n#k` (`1 <= k <= 5`).
- Computes trigger instants strictly after `after` (truncated to whole seconds, starting at `after + 1s`) up to `count` runs (stops early if year bounds are exhausted).
- IANA DST handling: spring-forward nonexistent local wall-clock times are skipped; fall-back repeated local wall-clock times fire at most once on their first (earlier/DST) occurrence and never duplicate.

## Output Contract

```json
[{
  "name": "basic_utc", "valid": true, "error": null, "timezone": "UTC",
  "runs": [
    { "utc": "2026-01-01T00:05:00Z", "local": "2026-01-01T00:05:00+00:00", "epoch_sec": 1767225900 }
  ]
}]
```

- `utc`: ISO-8601 second-precision UTC string (`YYYY-MM-DDTHH:MM:SSZ`).
- `local`: wall-clock time in `timezone` with numeric UTC offset (`YYYY-MM-DDTHH:MM:SS±HH:MM`).
- `epoch_sec`: integer Unix seconds.
- Invalid case (malformed expression, invalid timezone/timestamp/count): `valid: false`, non-empty `error`, `timezone`, `runs: []`.

## Testing

```bash
npm test            # node --test tests/*.mjs
# or: node --test tests/test_quartz.mjs
node bin/quartz-next.mjs fixtures/dst_calendar.json
```

The `dst_calendar` case (`0 30 2 1W,LW * ? 2026-2028`, `America/New_York`, after `2026-02-27T00:00:00Z`, count 6) now yields, in order:

`2026-02-27T07:30:00Z` (local `02:30-05:00`, Feb `LW`),
`2026-03-02T07:30:00Z` (`02:30-05:00`, Mar `1W`),
`2026-03-31T06:30:00Z` (`02:30-04:00`, Mar `LW`),
`2026-04-01T06:30:00Z` (Apr `1W`),
`2026-04-30T06:30:00Z` (Apr `LW`),
`2026-05-01T06:30:00Z` (May `1W`).

Dedicated tests cover the 2026-03-08 spring-forward gap (`02:30` nonexistent → skipped) and the 2026-11-01 fall-back overlap (`01:00–01:59` fire only on the first EDT pass, no `06:xx` duplicates), plus every supported special token and parser validation rule.
