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
