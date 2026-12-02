# rrulesched

Zero-dependency Python 3.9 iCalendar recurrence expansion engine strictly following **RFC 5545 §3.3.10 (`RRULE`)** and **§3.8.5 (`EXDATE` / `RDATE`)**.

## Layout

- `rrule_expand.py`: CLI entry point.
- `rrulesched/__init__.py`: Package exports (`expand_schedule`, `RRuleError`).
- `rrulesched/engine.py`: RRULE parser, validator, and recurrence expander.
- `fixtures/`: Sample schedule JSON files (`basic_daily.json`, `complex_schedule.json`).
- `tests/test_rrule.py`: `unittest` suite.

## Input JSON

Each JSON file defines one schedule object (timestamps in UTC: `YYYY-MM-DDTHH:MM:SSZ` or `YYYYMMDDTHHMMSSZ`):

```json
{
  "name": "weekly_digest",
  "dtstart": "2026-01-05T09:00:00Z",
  "rrule": "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=MO,SU;WKST=SU",
  "rdate": ["2026-01-20T09:00:00Z"],
  "exdate": ["2026-01-05T09:00:00Z"],
  "window_start": "2026-01-01T00:00:00Z",
  "window_end": "2026-12-31T23:59:59Z",
  "limit": 20
}
```

- `name` (optional): defaults to filename stem.
- `dtstart` (required): recurrence start UTC timestamp; `rrule` (required): RFC 5545 rule string (optional leading `RRULE:`).
- `rdate` / `exdate` (optional): UTC timestamp lists; `exdate` takes precedence over both `rrule` and `rdate`, duplicates are collapsed.
- `window_start` / `window_end` (optional): inclusive output filter applied after `COUNT` / `UNTIL` evaluation.
- `limit` (optional, default `50`): cap for unbounded rules without `COUNT`, `UNTIL`, or `window_end`.

## CLI & Output Contract

```bash
python3 -B rrule_expand.py fixtures/basic_daily.json [more.json ...]
```

Prints a JSON array (argument order) to `stdout` and exits `0` (`2` if no args). Each item:

```json
{
  "name": "weekly_digest",
  "valid": true,
  "error": null,
  "occurrences": ["2026-01-18T09:00:00Z", "2026-01-19T09:00:00Z", "2026-01-20T09:00:00Z"]
}
```

- `occurrences`: sorted unique UTC timestamps in `YYYY-MM-DDTHH:MM:SSZ` format.
- Invalid rules (e.g., `COUNT` + `UNTIL` together, illegal `FREQ`/`BYxxx` combinations, out-of-range values, duplicate parts) return `valid: false`, non-empty `error`, and `occurrences: []`.
