# httpneg

Zero-dependency Python 3.9 RFC 9110 HTTP content negotiation (§12) and Range / If-Range (§13.1.5, §14) arbitration engine.

## Layout

- `httpneg/__init__.py`, `httpneg/negotiate.py`, `httpneg/ranges.py`: Exports `NegotiationError`, `parse_qvalue`, `parse_accept`, `parse_accept_encoding`, `parse_accept_language`, `negotiate_representation`, `parse_http_date`, `parse_etag`, `evaluate_if_range`, `parse_range_header`, `evaluate_range`, `evaluate_request`, `evaluate_case`.
- `neg_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_negotiation.json`, `strict_rfc9110.json`); `tests/test_httpneg.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B neg_check.py fixtures/basic_negotiation.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `negotiate`: `{"op": "negotiate", "headers": dict, "variants": list[dict]}`.
  - `range`: `{"op": "range", "headers": dict, "resource": {"length": int, "etag"?: str, "last_modified"?: str}, "max_ranges"?: int}` (default `max_ranges`: `16`).
  - `dispatch`: `{"op": "dispatch", "headers": dict, "variants": list[dict], "max_ranges"?: int}`. Negotiates a variant first; on `406` returns `406` immediately; on `200` runs `If-Range`/`Range` arbitration against the selected variant's `length`, `etag`, and `last_modified`.

Header lookup is case-insensitive (`str` or `list[str]` joined with `", "`; `If-Range` requires a single `str` value and fails matching if multi-valued). Duplicate header names differing only by case within one `headers` object raise `NegotiationError`. Each variant requires unique non-empty `id`, concrete `content_type` (no `*`), optional `encoding` (token, default `"identity"`, not `"*"`), optional `language` (BCP 47 tag or `null`, not `"*"`), and for `dispatch` a non-negative integer `length` (plus optional `etag`/`last_modified`). Invalid schemas (bad types, empty `variants`, duplicate `id`, negative/bool `length`, `max_ranges < 1` or bool, unknown `op`) return `valid: false` with exit code `1`.

## RFC 9110 Rules Summary

- **Quality values (§12.4.2)**: `qvalue` matches `0`, `0.` plus up to 3 digits, `1`, or `1.` plus up to 3 zeros (`^(0([.][0-9]{0,3})?|1([.]0{0,3})?)$`). Missing `q` defaults to `1.0`. Parameter name `q` is case-insensitive. Entries with invalid `qvalue`, duplicate `q`, or malformed syntax are skipped; if a non-empty `Accept` / `Accept-Encoding` / `Accept-Language` header yields zero valid entries, no variant matches (`406`, except `Accept-Encoding` where implicit `identity` still applies if neither `identity` nor `*` appeared).
- **`Accept` (§12.5.1)**: Missing or OWS-only `Accept` matches everything at `q=1.0`. Comma- and semicolon-splitting must respect quoted parameter values. Media ranges allow `*/*`, `type/*`, and `type/subtype` (case-insensitive; `*/subtype` is invalid and skipped). Parameters before `q` are media-type parameters (no duplicates; `charset` value is case-insensitive, other parameter values are case-sensitive); parameters after `q` are `accept-ext` and ignored for matching. Specificity for a matching range is `(type_rank, len(params))` where `type_rank` is `2` (`type/subtype`), `1` (`type/*`), `0` (`*/*`). A variant uses the `q` of its highest-specificity matching range (max `q` on ties), so an explicit `q=0` overrides less-specific wildcards.
- **`Accept-Encoding` (§12.5.3)**: Coding names are case-insensitive. Missing header accepts all codings at `q=1.0`. Present OWS-only empty header (`""`) accepts only `identity` (`q=1.0`) and rejects encoded variants (`q=0.0`). For non-empty headers, exact coding match overrides `*`; if neither the variant's coding nor `*` is listed, `identity` remains implicitly acceptable at fallback `q=0.001` (explicit matches beat implicit fallback on ties), while non-`identity` codings get `q=0.0`. Explicit `identity;q=0` or `*;q=0` rejects `identity` and yields `406` when no other variant matches.
- **`Accept-Language` (§12.5.4, RFC 4647 §3.3.1)**: Tags are case-insensitive BCP 47 sequences (`[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8})*`) or `*`. Missing or OWS-only header accepts all variants at `q=1.0`. A range `R` matches variant tag `L` iff `R == "*"`, `L == R`, or `L.startswith(R + "-")` (never matching partial subtags such as `zh-Ha` against `zh-Hans`, nor longer range `zh-Hans` against `zh`). Variants with `language: null` match only `*` (or absent/empty header). Specificity is the number of matched subtags (`0` for `*`), so longer prefix `q=0` overrides shorter prefixes or `*`.
- **Variant selection & `Vary` (§12.5.5)**: Variants with any dimension `q == 0` are unacceptable (`406` if none remain). Surviving variants are ranked by descending `(q_accept * q_encoding * q_language, q_accept, q_encoding, explicit_encoding, q_language, accept_spec, enc_spec, lang_spec)` then ascending input index. `quality.combined` is rounded to 9 decimals. `Vary` lists dimensions in canonical order `["Accept", "Accept-Encoding", "Accept-Language"]` whenever either the request contains that header or `variants` differ along that dimension.
- **`If-Range` (§13.1.5)**: Evaluated only when `Range` is present and non-empty; otherwise ignored (`if_range_matched: null`). ETag form (`"..."` or `W/"..."`, case-sensitive `W/`) uses RFC 9110 §8.8.3.2 strong comparison: any weak ETag on request or resource (or missing resource ETag) fails matching (`if_range_matched: false`, fallback `200`). HTTP-date form supports all 3 RFC 9110 §5.6.7 formats (IMF-fixdate, RFC 850 with `00..69 -> 2000+y` / `70..99 -> 1900+y`, and asctime; real calendar date and `GMT` required for fixdate/RFC 850) and requires exact second-level timestamp equality with `last_modified` (`==`), else falls back to `200`.
- **`Range` & `Content-Range` (§14)**: Unit is case-insensitive; only `bytes` is supported. Unknown units (e.g. `items=0-5`) or syntactically invalid `Range` headers (missing `=`, empty set, empty list elements, specs not matching `N-M`, `N-`, or `-N`) are ignored and return `200`. Valid specs are evaluated against `total_length`: `FIRST-LAST` requires `FIRST <= LAST` and `FIRST < total_length` (clamping `LAST` to `total_length - 1`); `FIRST-` requires `FIRST < total_length`; `-SUFFIX` requires `total_length > 0` and `SUFFIX > 0` (clamping to `[max(0, total_length - SUFFIX), total_length - 1]`). If `len(specs) > max_ranges`, fall back to `200` (Range Bomb protection). If no spec is satisfiable (including `500-400`, `-0`, out-of-bounds, or any syntactically valid `bytes=...` on `length == 0`), return `416` with `content_range: "bytes */<total_length>"`. If the sum of raw valid range lengths exceeds `2 * total_length`, fall back to `200` (overlap Range Bomb protection). Otherwise sort by `start`, merge overlapping and adjacent (`next_start <= prev_end + 1`) intervals, and return `206` (`multipart: false` with top-level `content_range` for 1 merged range; `multipart: true` with `content_range: null` for 2+ merged ranges).

## Output Contract

```json
[{
  "name": "basic_negotiation",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "negotiate", "status": 200, "selected": "json_gzip_en",
      "content_type": "application/json; charset=utf-8", "encoding": "gzip", "language": "en-US",
      "quality": {"accept": 0.9, "encoding": 1.0, "language": 1.0, "combined": 0.9},
      "vary": ["Accept", "Accept-Encoding", "Accept-Language"]
    },
    {
      "op": "range", "status": 206, "if_range_matched": true, "multipart": false,
      "content_range": "bytes 0-99/1000",
      "ranges": [{"start": 0, "end": 99, "length": 100, "content_range": "bytes 0-99/1000"}]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
