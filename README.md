# rateledger

Zero-dependency Python 3.9 strict RFC 3339 timestamp parser and multi-tenant atomic token-bucket / sliding-window rate-limit ledger with exact `Retry-After` and `RateLimit` header computation.

## Layout

- `rateledger/__init__.py`, `rateledger/rfc3339.py`, `rateledger/limiter.py`: Exports `RateLimitError`, `parse_rfc3339`, `RateLedger`, `evaluate_case`.
- `rate_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_ledger.json`, `strict_rateledger.json`); `tests/test_rateledger.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B rate_check.py fixtures/basic_ledger.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `tiers` (optional `dict` mapping tier name to `{"rules": list[dict]}`).
- `tenants` (optional `dict` mapping tenant id to either a tier name `str` or `{"tier": str, "rules"?: list[dict]}`).
- `operations` (`list`):
  - `parse_time`: `{"op": "parse_time", "timestamp": str}`.
  - `check`: `{"op": "check", "tenant": str, "timestamp": str, "cost"?: int, "endpoint"?: str}` (`cost` defaults to `1`, `endpoint` defaults to `"*"`).
  - `inspect`: `{"op": "inspect", "tenant": str, "timestamp": str, "endpoint"?: str}` (read-only snapshot; consumes no quota and does not advance tenant clock; dimension objects omit `allowed`).

Rule schema (`token_bucket` or `sliding_window`):
- Common: unique `id` (non-empty `str`, no whitespace, control chars, `"`, `;`, or `,`), `type`, optional non-empty `endpoints: list[str]` (default `["*"]`; a rule applies to an operation when `"*"` or the operation's `endpoint` is in `endpoints`).
- `token_bucket`: positive integers (strict `int`, non-`bool`) `capacity` (burst cap), `refill_tokens`, `refill_ms`.
- `sliding_window`: positive integers (strict `int`, non-`bool`) `limit`, `window_ms`.

Invalid schemas, unknown tenants/tiers, duplicate rule ids, invalid timestamps, or per-tenant timestamp regression return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 3339 & Rate Ledger Rules Summary

- **Strict RFC 3339 parsing (`parse_rfc3339`)**:
  - Exact syntax `YYYY-MM-DD[T|t]HH:MM:SS(.f{1,9})?(Z|z|[+-]HH:MM)`. Rejects space separator, missing timezone, empty fraction (`.Z`), >9 fractional digits, missing colon in offset (`+0800`), or out-of-range offsets (`+24:00`, `-24:00`, `+08:60`).
  - Strict calendar validation: month `01..12`, 30/31-day months, Gregorian leap years (`y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)`). Rejects `1900-02-29`, `2025-02-29`, `2024-04-31`.
  - Timezone semantics: `Z`/`z` and `+00:00` set `offset_minutes = 0, unknown_local_offset = false`; `-00:00` (RFC 3339 §4.3) sets `offset_minutes = 0, unknown_local_offset = true`.
  - Leap second `23:59:60`: `second == 60` is valid only when the timestamp converts to UTC `23:59:60` (e.g., `2016-12-31T23:59:60Z` or `2017-01-01T07:59:60+08:00`); rejected otherwise. Valid leap seconds set `leap_second = true` and normalize monotonically to the next UTC second boundary (`epoch_ns = (utc_23_59_59 + 1) * 10**9`, `epoch_ms = (utc_23_59_59 + 1) * 1000`).
  - Integer subsecond scaling: 1..9 fractional digits right-padded with zeros to 9 digits give integer `frac_ns`; `epoch_ns = utc_sec * 1_000_000_000 + frac_ns`, `epoch_ms = epoch_ns // 1_000_000` (no floating-point math). `canonical_utc` formats the normalized UTC time as `YYYY-MM-DDTHH:MM:SSZ` (or `YYYY-MM-DDTHH:MM:SS.<trimmed_frac>Z` when `frac_ns > 0`).
- **Per-tenant monotonic clock**:
  - Each tenant maintains its latest `check` timestamp `last_ts_ms`. Any `check` or `inspect` for that tenant with `epoch_ms < last_ts_ms` raises `RateLimitError`. Different tenants have independent clocks.
- **Pure-integer token bucket (`token_bucket`)**:
  - Uses exact integer scaled units `units` with denominator `refill_ms`, starting full at `max_units = capacity * refill_ms`.
  - Over elapsed `delta_ms = max(0, now_ms - last_ms)`, refills `avail_units = min(max_units, units + delta_ms * refill_tokens)` with zero floating-point drift.
  - Needs `need_units = cost * refill_ms`. If `cost > capacity`, permanently rejected (`wait_ms = None`). If `avail_units >= need_units`, passes with `post_units = avail_units - need_units`. Otherwise rejected with exact ceiling wait `wait_ms = (need_units - avail_units + refill_tokens - 1) // refill_tokens`.
  - Snapshot reports integer `remaining = cur_units // refill_ms`, `remaining_micro = (cur_units * 1_000_000) // refill_ms`, `reset_ms = 0` when full else `(max_units - cur_units + refill_tokens - 1) // refill_tokens`, and `reset_sec = (reset_ms + 999) // 1000`.
- **Half-open sliding window (`sliding_window`)**:
  - Strict left-open right-closed window `(now_ms - window_ms, now_ms]`: entries with `entry_ts <= now_ms - window_ms` are expired and evicted.
  - With active total `used`: if `cost > limit`, permanently rejected (`wait_ms = None`). If `used + cost <= limit`, passes and appends `(now_ms, cost)`. Otherwise rejected: accumulating oldest active entries until `freed >= used + cost - limit` finds the earliest releasing entry at `exp_ts`, giving exact `wait_ms = (exp_ts + window_ms) - now_ms`.
  - Snapshot reports `remaining = max(0, limit - cur_used)`, `reset_ms = 0` when active log is empty else `(oldest_active_ts + window_ms) - now_ms`, and `reset_sec = (reset_ms + 999) // 1000`.
- **Atomic multi-rule pre-check, rollback, `Retry-After` & `RateLimit` headers**:
  - All matching rules for `(tenant, endpoint)` are evaluated before mutating any state. Only when every rule passes are all rule states committed (`allowed: true, status: 200, retry_after_ms: 0, retry_after_sec: 0, violated_rules: []`).
  - If any rule is exceeded, **the entire request rolls back with zero quota deducted from any passing rule** (`allowed: false, status: 429`).
  - On rejection, if any violated rule has `wait_ms is None` (cost exceeds capacity/limit), `retry_after_ms` and `retry_after_sec` are `null` and no `Retry-After` header is emitted. Otherwise `retry_after_ms = max(wait_ms of violated rules)`, `retry_after_sec = (retry_after_ms + 999) // 1000`, and `"Retry-After": str(retry_after_sec)` is added.
  - Headers (sorted alphabetically):
    - `RateLimit-Policy`: `", "`-joined `"<rule_id>";q=<limit>;w=<w_sec>` where `w_sec = (refill_ms + 999) // 1000` for `token_bucket` (`limit = capacity`) and `(window_ms + 999) // 1000` for `sliding_window`.
    - `RateLimit`: `", "`-joined `"<rule_id>";r=<remaining>;t=<reset_sec>`.

## Output Contract

```json
[{
  "name": "basic_ledger",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse_time",
      "epoch_ms": 1735689600500,
      "epoch_ns": 1735689600500000000,
      "offset_minutes": 0,
      "unknown_local_offset": false,
      "leap_second": false,
      "canonical_utc": "2025-01-01T00:00:00.5Z"
    }
  ]
}]
```
