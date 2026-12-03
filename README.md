# corsgate

Zero-dependency Python 3.9 Fetch Standard CORS policy, `Origin` tuple parser, preflight arbitrator, and `Vary` normalizer.

## Layout

- `corsgate/__init__.py`, `corsgate/origin.py`, `corsgate/policy.py`: Exports `CorsError`, `parse_origin`, `is_same_origin`, `is_cors_safelisted_request`, `evaluate_cors`, `evaluate_case`.
- `cors_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_cors.json`, `strict_cors.json`); `tests/test_corsgate.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cors_check.py fixtures/basic_cors.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `parse_origin`: `{"op": "parse_origin", "origin": str, "target_origin"?: str | null}`.
  - `evaluate`: `{"op": "evaluate", "policy": dict, "request": {"method": str, "headers": dict}}`.

Schema validation rules (violations return `valid: false` with exit code `1`):
- `case` must be an object with a `list` of `operations`; each `op` must be `"parse_origin"` or `"evaluate"`.
- In `parse_origin`, `origin` must be a `str`; if `target_origin` is non-null, it must be a `str` that parses as a valid origin (including `"null"`).
- In `evaluate`, `policy` and `request` must be dicts; `request.method` must be a non-empty valid HTTP token `str`; `request.headers` must be a dict mapping `str` header names to `str` or `list[str]` values, with no duplicate header names differing only by case.
- Policy fields:
  - `target_origin` (`str | null`, default `null`): if provided, must be a valid non-`"null"` origin.
  - `allowed_origins` (`list[str]`, default `[]`): each entry must be `"*"`, `"null"`, or a valid origin (normalized automatically).
  - `allow_credentials` (`bool`, default `false`).
  - `allowed_methods` (`list[str]`, default `["GET", "HEAD", "POST"]`): each entry must be `"*"` or a valid HTTP token (case-sensitive).
  - `allowed_headers` (`list[str]`, default `[]`): each entry must be `"*"` or a valid HTTP token (matched case-insensitively).
  - `exposed_headers` (`list[str]`, default `[]`): each entry must be `"*"` or a valid HTTP token.
  - `max_age` (`int | null`, default `null`): must be a non-negative `int` (not `bool`); negative integers or non-integers raise `CorsError`.
  - `max_age_cap` (`int`, default `86400`): must be a positive `int` (not `bool`).
  - `existing_vary` (`str | list[str]`, default `[]`): pre-existing response `Vary` header tokens to merge and normalize.

## Fetch Standard Rules Summary

- **Strict `Origin` parsing**:
  - Only `"null"` (exact lowercase, no surrounding whitespace) or `scheme://host[:port]` is valid.
  - Reject leading/trailing whitespace, control characters, userinfo (`@`), any path (including trailing `/`), query (`?`), or fragment (`#`).
  - `scheme` matches `[A-Za-z][A-Za-z0-9+.-]*` and normalizes to lowercase. Default ports (`http: 80`, `https: 443`, `ws: 80`, `wss: 443`) are omitted in serialized form and stored as `tuple.port = null`, making `HTTP://Example.COM:80` equivalent to `http://example.com`.
  - `host` supports ASCII DNS hostnames (lowercase normalized, labels `[a-z0-9-]+` without leading/trailing `-`, no empty labels or trailing dot), IPv4 literals (strict dotted-quad, no leading zeros), and bracketed IPv6 literals normalized to canonical RFC 5952 compressed form (`[2001:0db8::0001]` -> `[2001:db8::1]`).
  - `port`, if given, must be non-empty ASCII digits without leading zeros in range `1..65535`.
  - **Same-origin**: Two origins are same-origin iff both are valid non-`"null"` origins with identical normalized `(scheme, host, port)`. Two `"null"` origins are never same-origin (`false`).
- **Request classification**:
  - Missing `Origin` header -> `kind: "no_origin"`, `allowed: true`, `status: 200`, `origin: null`, no `Access-Control-*` headers.
  - Multi-valued or syntactically invalid `Origin` header -> `kind: "invalid_origin"`, `allowed: false`, `status: 403`, `reason: "invalid_origin"`.
  - When `policy.target_origin` is set and same-origin with request `Origin` -> `kind: "same_origin"`, `allowed: true`, `status: 200`, no `Access-Control-*` headers.
  - Otherwise cross-origin:
    - **Preflight (`kind: "cors_preflight"`)**: exact uppercase `method == "OPTIONS"` with both `Origin` and non-empty `Access-Control-Request-Method` header present. (`OPTIONS` without `Access-Control-Request-Method` is NOT a preflight; it is classified as `cors_actual`.)
    - **Simple request (`kind: "cors_simple"`)**: exact uppercase `method` in `{"GET", "HEAD", "POST"}`, every request header other than `Origin` is in `{"accept", "accept-language", "content-language", "content-type"}`, each such header value is at most 128 UTF-8 bytes without forbidden control bytes (`< 0x20` other than `0x09`, or `0x7F`), `Accept-Language` and `Content-Language` contain only `[0-9A-Za-z *,-.;=]`, and if `Content-Type` is present its media essence (before `;`, trimmed and lowercased, parameters ignored) is one of `application/x-www-form-urlencoded`, `multipart/form-data`, or `text/plain`.
    - All other non-preflight cross-origin requests -> `kind: "cors_actual"`.
- **Origin authorization & credentials safety**:
  - Let `concrete = {norm(o) for o in allowed_origins if o != "*"}` and `has_wildcard = "*" in allowed_origins`.
  - When `allow_credentials` is `true`:
    - Reflecting `"null"` is always forbidden (`allowed: false`, `status: 403`, `reason: "credentials_null_origin_forbidden"`), even if `"null"` or `"*"` is listed.
    - Wildcard `"*"` never authorizes arbitrary origins and `Access-Control-Allow-Origin: *` is never emitted. Only origins matching `concrete` (excluding `"null"`) are allowed, reflecting that single normalized origin along with `Access-Control-Allow-Credentials: true`.
    - Otherwise reject with `status: 403` and `reason: "credentials_wildcard_forbidden"` if `has_wildcard`, else `"origin_not_allowed"`.
  - When `allow_credentials` is `false`:
    - If request `Origin` is in `concrete`, allow and reflect that single normalized origin.
    - Else if `has_wildcard`, allow and emit `Access-Control-Allow-Origin: *`.
    - Else reject with `status: 403`, `reason: "origin_not_allowed"`.
- **Preflight arbitration (`cors_preflight`)**:
  - Validate `Origin` authorization first.
  - `Access-Control-Request-Method` must be a single valid HTTP token (else reject `403`, `reason: "invalid_request_method"`). Allowed if it is in `{"GET", "HEAD", "POST"}`, in `allowed_methods`, or (`not allow_credentials` and `"*"` in `allowed_methods`). Otherwise reject `403`, `reason: "method_not_allowed"`.
  - `Access-Control-Request-Headers` (optional): split on `,`, strip OWS, lowercase; empty/invalid tokens reject `403`, `reason: "invalid_request_headers"`. Each requested header is allowed if it is in `{"accept", "accept-language", "content-language"}`, in lowercased `allowed_headers`, or (`not allow_credentials` and `"*"` in `allowed_headers` and `header != "authorization"`). Notice `authorization` is never covered by `*` and must be listed explicitly; `content-type` when requested in preflight is not exempt. Otherwise reject `403`, `reason: "header_not_allowed"`.
  - On success (`status: 204`):
    - Emit `Access-Control-Allow-Origin` (and `Access-Control-Allow-Credentials: true` if `allow_credentials`).
    - Emit `Access-Control-Allow-Methods`: `"*"` if `not allow_credentials` and `"*"` in `allowed_methods`; else sorted comma-space joined concrete methods (including requested method if it is a safelisted method).
    - Emit `Access-Control-Allow-Headers`: if `not allow_credentials` and `"*"` in `allowed_headers`, emit `"*, authorization"` when `"authorization"` is also explicitly listed, else `"*"`; otherwise sorted comma-space joined concrete allowed headers plus any preflight-safelisted requested headers (omit header if empty).
    - Emit `Access-Control-Max-Age`: if `max_age` is not `null`, `str(min(max_age, max_age_cap))`.
- **Actual cross-origin responses (`cors_simple` / `cors_actual`)**:
  - On success (`status: 200`): emit `Access-Control-Allow-Origin`, optional `Access-Control-Allow-Credentials: true`, and `Access-Control-Expose-Headers` (if `not allow_credentials` and `"*"` in `exposed_headers`, emit `"*"`; otherwise strip `"*"`, lowercase, deduplicate, sort, and emit comma-space joined if non-empty).
- **`Vary` normalization**:
  - Start from `policy.existing_vary`.
  - For cross-origin requests (`cors_simple`, `cors_actual`, `cors_preflight`): include `"Origin"` whenever single-origin reflection is emitted or `concrete` is non-empty; for `cors_preflight`, also include `"Access-Control-Request-Method"` and `"Access-Control-Request-Headers"`.
  - If `"*"` is present in the collected set, collapse to `["*"]`. Otherwise deduplicate case-insensitively, normalize header names to standard Title-Case (`Origin`, `Access-Control-Request-Method`, `Access-Control-Request-Headers`, `Accept-Encoding`, etc.), and order `Origin`, `Access-Control-Request-Method`, `Access-Control-Request-Headers` first, followed by remaining tokens in ascending lowercase order. When non-empty, set `headers["Vary"] = ", ".join(vary)`.

## Output Contract

```json
[{
  "name": "basic_cors",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse_origin", "valid": true, "is_null": false,
      "serialized": "https://app.example.com",
      "tuple": {"scheme": "https", "host": "app.example.com", "port": null},
      "same_origin": true
    },
    {
      "op": "evaluate", "kind": "cors_simple", "allowed": true, "status": 200,
      "reason": null, "origin": "https://app.example.com",
      "headers": {"Access-Control-Allow-Origin": "https://app.example.com", "Vary": "Origin"},
      "vary": ["Origin"]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
