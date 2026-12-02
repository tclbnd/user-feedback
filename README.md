# httpcache

Zero-dependency Python 3.9 RFC 9110/9111 HTTP cache freshness, `Vary` matching, and conditional request arbitration engine.

## Layout

- `httpcache/__init__.py`, `httpcache/headers.py`, `httpcache/engine.py`: Exports `CacheError`, `parse_cache_control`, `parse_http_date`, `parse_etag`, `compare_etag`, `match_vary`, `compute_age`, `evaluate_preconditions`, `evaluate_cache_entry`, `evaluate_case`.
- `cache_eval.py`: CLI; `fixtures/`: JSON cases (`basic_fresh.json`, `proxy_arbitration.json`); `tests/test_httpcache.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cache_eval.py fixtures/basic_fresh.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

Case object: `{"name": str (optional, stem default), "operations": [op, ...]}`.
Header objects map case-insensitive field names to `str` or `list[str]`. Single-value headers (`Date`, `Age`, `Expires`, `ETag`, `Last-Modified`, `If-Modified-Since`, `If-Unmodified-Since`) must not repeat; multi-value headers (`Cache-Control`, `Vary`, `If-Match`, `If-None-Match`, and headers referenced by `Vary`) accept `str` or `list[str]`.

### Operations

1. `parse_cc`: `{"op": "parse_cc", "value": str | list[str]}`
   - Parses RFC 9111 §5.2 directives (case-insensitive names, quoted values with `\"`/`\\` escapes and commas inside quotes, extension directives).
   - Numeric directives (`max-age`, `s-maxage`, `min-fresh`, `stale-while-revalidate`, and valued `max-stale`) must be non-negative decimal integers (`0-9+`, optional quotes). Bare `max-stale` yields `"any"`.
   - Duplicate resolution (strictest wins): `min` for `max-age`/`s-maxage`/`stale-while-revalidate`/`max-stale` (integer stricter than `"any"`); `max` for `min-fresh`; for `no-cache`/`private`, bare `true` overrides field lists, otherwise lowercase sorted union of field names; other extensions keep last value (`true` if bare).
   - Rejects unclosed quotes, invalid tokens, missing values after `=`, negative/non-integer delta-seconds.

2. `eval_preconditions`: `{"op": "eval_preconditions", "method": str, "request_headers": {}, "response_headers": {}, "representation_exists": true}`
   - Evaluates RFC 9110 §13.1 & §13.2.2 in strict order:
     1. `If-Match`: `*` requires `representation_exists`; otherwise strong ETag comparison (any `W/` fails). Failure -> `412`. Success skips Step 2.
     2. `If-Unmodified-Since` (only when `If-Match` absent and valid HTTP-date): if `last_modified > ius` -> `412`.
     3. `If-None-Match`: `*` matches when `representation_exists`; otherwise weak ETag comparison (ignores `W/`). Match -> `304` for `GET`/`HEAD`, `412` for other methods. Non-match skips Step 4.
     4. `If-Modified-Since` (only when `If-None-Match` absent, method is `GET`/`HEAD`, and valid HTTP-date): if `last_modified <= ims` -> `304`.
   - ETag strict validation: optional uppercase `W/` + quoted `opaque-tag` (`%x21 / %x23-7E / %x80-FF`, no spaces/quotes/control chars). Quote-aware comma splitting in `If-Match`/`If-None-Match`; mixing `*` with other tags or empty list fails.
   - HTTP-date supports IMF-fixdate, RFC 850 (2-digit year `00..69 -> 2000..2069`, `70..99 -> 1970..1999`), and `asctime()`. Invalid `If-Modified-Since`/`If-Unmodified-Since` dates are ignored per RFC 9110 §13.1.3–4.

3. `eval_cache`: `{"op": "eval_cache", "cache_type": "shared"|"private", "now": int, "request": {"method": str, "headers": {}}, "stored": {"status": 200, "request_time": int, "response_time": int, "request_headers": {}, "response_headers": {}}}`
   - Requires `request_time <= response_time <= now` (non-bool ints), `100 <= status <= 599`, valid `Date`/`Age`/`Cache-Control`/`ETag`/`If-Match`/`If-None-Match`.
   - Storage (`storable`): false on response `no-store`; in `shared` cache, false on bare `private`, or when stored `request_headers` has non-empty `Authorization` without response `public`, `must-revalidate`, or `s-maxage` (RFC 9111 §3.5). Field-scoped `no-cache="..."` and (in `shared`) `private="..."` populate sorted `strip_headers`.
   - `Vary` (RFC 9111 §4.1): lowercase unique sorted field names; any `*` forces `vary_match = false` (`vary_mismatched_fields = ["*"]`). Otherwise compares case-insensitive header lookup with absent distinct from `""`, multi-value join with `", "`, OWS collapse, and comma-spacing normalization (values remain case-sensitive).
   - `Age` (RFC 9111 §4.2.3): `apparent_age = max(0, response_time - date_value)` (`0` if `Date` absent), `response_delay = response_time - request_time`, `corrected_age_value = age_value + response_delay`, `initial_age = max(apparent_age, corrected_age_value)`, `resident_time = now - response_time`, `current_age = initial_age + resident_time`.
   - Freshness (RFC 9111 §4.2.1): priority `s-maxage` (only `shared`) > `max-age` > `Expires` (invalid date treated as expired `0`; baseline `Date` or `response_time`, clamped `>= 0`) > `0` (`"none"`). `is_fresh = freshness_lifetime > current_age` (strict `>`).
   - Arbitration:
     - Non-`GET`/`HEAD` -> `BYPASS` (`RETURN_504` if `only-if-cached`); request `no-store` -> `BYPASS` (`RETURN_504` if `only-if-cached`); not `storable` or not `vary_match` -> `MISS` (`RETURN_504` if `only-if-cached`).
     - Request `no-cache` or bare response `no-cache` -> `REVALIDATE`.
     - Request `max-age`: `0` forces `REVALIDATE`; `N > 0` requires `current_age <= N`. Request `min-fresh=F` requires `is_fresh` and `freshness_lifetime - current_age >= F` (no stale fallback).
     - If fresh and request constraints pass -> `HIT`.
     - If stale and request `max-age` passes and no `min-fresh`: if response `must-revalidate` (or `shared` `proxy-revalidate`) -> `REVALIDATE`; else if response `stale-while-revalidate=S > 0` and `current_age - freshness_lifetime < S` -> `STALE_WHILE_REVALIDATE` (`background_revalidate: true`); else if request `max-stale` (`"any"` or `current_age - freshness_lifetime <= max_stale`) -> `STALE_HIT`; else `REVALIDATE`.
     - Any `REVALIDATE` with request `only-if-cached` becomes `RETURN_504` (`status: 504`).
     - Served decisions (`HIT`, `STALE_HIT`, `STALE_WHILE_REVALIDATE`) evaluate `precondition`; final `status` is `stored.status` if `proceed`, else `precondition.status` (`304`/`412`). `revalidation_headers` includes `if-none-match`/`if-modified-since` only on `REVALIDATE` or `STALE_WHILE_REVALIDATE`.

## Output Contract

```json
[{
  "name": "basic_fresh", "valid": true, "error": null,
  "results": [
    {"op": "parse_cc", "directives": {"max-age": 60, "public": true}},
    {"op": "eval_preconditions", "proceed": false, "status": 304, "matched_rule": "if-none-match", "evaluated": ["if-none-match"]},
    {
      "op": "eval_cache", "decision": "HIT", "status": 200, "background_revalidate": false,
      "storable": true, "vary_fields": ["accept-encoding"], "vary_match": true, "vary_mismatched_fields": [],
      "age": {"apparent_age": 0, "response_delay": 0, "corrected_age_value": 0, "initial_age": 0, "resident_time": 10, "current_age": 10},
      "freshness_lifetime": 60, "freshness_source": "max-age", "remaining_freshness": 50, "is_fresh": true,
      "strip_headers": [], "precondition": {"proceed": true, "status": null, "matched_rule": null, "evaluated": []},
      "revalidation_headers": {}
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
