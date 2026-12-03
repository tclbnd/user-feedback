# digestauth

Zero-dependency Python 3.9 RFC 7616 HTTP Digest Access Authentication and mutual-authentication state engine.

## Layout

- `digestauth/__init__.py`, `digestauth/header.py`, `digestauth/engine.py`: Exports `DigestAuthServer`, `DigestError`, `compute_digest`, `compute_ha1`, `decode_ext_value`, `evaluate_case`, `format_authentication_info`, `format_www_authenticate`, `normalize_uri`, `parse_auth_header`, `uri_in_domain`, `uris_equivalent`.
- `digest_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_digest.json`, `strict_rfc7616.json`); `tests/test_digestauth.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B digest_check.py fixtures/basic_digest.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional non-empty `str`, defaults to file stem).
- `server` (`object`): stateful server configuration:
  - `realm` (required non-empty `str`, no control chars).
  - `users` (required `dict[str, str]` mapping non-empty usernames to password strings, no control chars).
  - `algorithm` (optional `str`, default `"SHA-256"`): one of `MD5`, `MD5-sess`, `SHA-256`, `SHA-256-sess` (case-insensitive).
  - `qop` (optional `list[str]`, default `["auth"]`): subset of `["auth", "auth-int"]` (case-insensitive, deduplicated in order, lowercased); `[]` allows RFC 2069 mode without `qop`.
  - `domain` (optional non-empty `list[str]`, default `["/"]`): protection space URI prefixes (origin-form `/...` or `http`/`https` absolute-form, no query, fragment, whitespace, or control chars).
  - `opaque` (optional non-empty `str` or `null`, default `null`).
  - `nonce_ttl` (optional positive `int`, rejecting `bool`, default `300`).
  - `userhash` (optional `bool`, default `false`): whether to advertise `userhash=true` in `WWW-Authenticate` challenges.
  - `charset_utf8` (optional `bool`, default `false`): whether to advertise `charset=UTF-8` in `WWW-Authenticate` challenges.
- `operations` (`list`): executed sequentially against one `DigestAuthServer`:
  - `challenge`: `{"op": "challenge", "now": int, "nonce"?: str, "algorithm"?: str, "qop"?: list[str], "domain"?: list[str], "opaque"?: str|null, "ttl"?: int, "userhash"?: bool, "charset_utf8"?: bool}`. Registers a nonce with `expires_at = now + ttl` (`now` is a non-negative `int`, rejecting `bool`; omitted `nonce` auto-generates `"n-0001"`, `"n-0002"`, ...; omitted `opaque` inherits `server.opaque` while explicit `"opaque": null` clears it; duplicate nonces fail the case).
  - `verify`: `{"op": "verify", "now": int, "method": str, "request_uri": str, "authorization"?: str|null, "body"?: str, "response_body"?: str, "host"?: str|null, "scheme"?: "http"|"https", "retry_nonce"?: str|null, "nextnonce"?: str|null}`. Defaults: `authorization=null`, `body=""`, `response_body=""`, `host=null`, `scheme="https"`, `retry_nonce=null`, `nextnonce=null`.
  - `snapshot`: `{"op": "snapshot", "now": int}`. Returns all registered nonces sorted by `nonce` with `expired: now >= expires_at`.

Invalid case schema, invalid server options, invalid `now`, invalid `method`, invalid `request_uri`/`host`/`scheme`, duplicate registered `nonce`/`retry_nonce`/`nextnonce`, or unknown `op` fail the case with `valid: false` and exit code `1`. Protocol-level authentication failures do not fail the case; they return `status: 401` with a fresh `WWW-Authenticate` challenge.

## RFC 7616 Rules Summary

- **Header parsing (`parse_auth_header`)**: Reject control chars (`0x00..0x08`, `0x0A..0x1F`, `0x7F`). When `expected_scheme` is set (default `"Digest"`), match scheme case-insensitively followed by OWS. Parse comma-separated `key=value` parameters with optional OWS around `=` and `,`, supporting quoted-strings with embedded commas and backslash-escaped `quoted-pair` (`\x -> x`). Parameter names are lowercased and must not repeat (case-insensitively). Reject unclosed quotes, dangling escapes, missing `=`, empty keys/values, trailing/empty comma items, or invalid unquoted tokens. Unknown extension parameters are parsed and ignored.
- **Algorithms & `H(A1)`**: Recognize `MD5`, `MD5-sess`, `SHA-256`, `SHA-256-sess` case-insensitively (canonical names preserve `-sess` lowercase). Missing `algorithm` in `Authorization` defaults to `"MD5"`. Let `H(x)` be lowercase hex MD5 (32 chars) or SHA-256 (64 chars) of UTF-8 bytes:
  - Non-`-sess`: `H(A1) = H(f"{username}:{realm}:{password}")`.
  - `-sess`: requires non-empty `cnonce`; `H(A1) = H(f"{H(f'{username}:{realm}:{password}')}:{nonce}:{cnonce}")`.
- **`qop`, `A2`, `nc` & `response`**:
  - With `qop="auth"`: `A2 = f"{method}:{auth_uri}"`. With `qop="auth-int"`: `A2 = f"{method}:{auth_uri}:{H(body)}"`. Digest: `H(f"{H_A1}:{nonce}:{nc}:{cnonce}:{qop}:{H(A2)}")`.
  - Without `qop` (RFC 2069): allowed only when the nonce's `qop` list is empty `[]`; if the nonce requires `qop`, omitting `qop` must be rejected (`qop_required`). Digest: `H(f"{H_A1}:{nonce}:{H(f'{method}:{auth_uri}')}")`.
  - `qop` is matched case-insensitively and normalized to lowercase. `response` must match algorithm hex length and is compared case-insensitively via `hmac.compare_digest`.
  - When `qop` is used, `nc` must strictly match `^[0-9a-fA-F]{8}$` with `int(nc, 16) >= 1` and strictly exceed `last_nc` for that `nonce` (`nc_int > last_nc`); replay or regression is rejected (`nonce_replay`). `last_nc` advances only on `200` success. The `nc` token as sent is used in digest calculation and echoed in `Authentication-Info`.
- **URI equivalence & `domain` prefix isolation**: `A2` uses the literal `uri` parameter from `Authorization`. For equivalence, normalize both `request_uri` and `uri` via RFC 3986 dot-segment removal (`remove_dot_segments`), keeping exact query string (distinguishing no `?` from empty `?`) and rejecting whitespace, control chars, or `#fragment`. If `uri` is absolute-form (`http`/`https`), its normalized `(scheme, lower_host, port_without_default)` must match the request origin (derived from absolute `request_uri`, or from `scheme` + `host`; if origin-form request has no `host`, absolute `uri` fails). For `domain` isolation, the normalized request path (and origin for absolute `domain` entries) must match at least one prefix: `"/"` matches all paths; prefix ending with `"/"` requires `path.startswith(prefix)`; otherwise requires `path == prefix or path.startswith(prefix + "/")`.
- **`userhash` & RFC 8187 `username*`**: `userhash` defaults to `"false"` (case-insensitive `"true"`/`"false"`; anything else -> `invalid_userhash`). `username` and `username*` are mutually exclusive (`conflicting_username`); `userhash=true` cannot be combined with `username*` (`userhash_with_ext_username`). `username*` must follow RFC 8187 `UTF-8'<lang>'<value-chars>` (case-insensitive `UTF-8`, optional ASCII `[A-Za-z0-9-]*` language tag, strict `%XX` + RFC 8187 `attr-char`, valid UTF-8 bytes). With `userhash=true`, `username` is matched case-insensitively via `hmac.compare_digest` against `H(f"{real_user}:{realm}")` using the algorithm's hash function, and `H(A1)` is computed with `real_user`.
- **Verification order & `stale` handling**:
  1. Missing/blank `authorization` -> `401`, `reason="missing_auth"`, `stale=false`.
  2. Header parse error -> `401`, `reason="malformed_header"`, `stale=false`.
  3. Missing `nonce` -> `missing_parameter`; unknown `nonce` -> `unknown_nonce` (`stale=false`). Otherwise locate nonce record (`expired = now >= expires_at`).
  4. Validate `realm` (`missing_parameter` / `realm_mismatch`), required `uri`/`response` (`missing_parameter`), `opaque` if required (`opaque_mismatch`), `algorithm` (`algorithm_mismatch`), `qop` (`qop_required` / `invalid_qop`), `cnonce` (`missing_parameter`), `nc` format (`invalid_nc`) and monotonic `nc_int > last_nc` (`nonce_replay`), URI equivalence (`uri_mismatch`), `domain` prefix (`domain_mismatch`), `userhash` (`invalid_userhash`), `username`/`username*` presence & mutual exclusion (`missing_parameter` / `conflicting_username` / `userhash_with_ext_username` / `invalid_username_ext`), user lookup & `response` digest (`bad_credentials`). Any failure here returns `401` with `stale=false`.
  5. If all credentials and checks pass and `expired` is `true`, do not advance `last_nc`; return `401`, `reason="nonce_expired"`, `stale=true` with a newly registered challenge nonce.
  6. Otherwise advance `last_nc` (when `qop` is used), register `nextnonce` if provided, and return `200`, `authenticated=true`, `reason="ok"`, `user=real_user`, `authentication_info=...`.
- **Deterministic header formatting**:
  - `WWW-Authenticate`: `Digest ` + `", "`-joined present fields in order: `realm="..."`, `domain="..."`, `nonce="..."`, `opaque="..."` (if set), `stale=true|false` (if `stale is not None`; omitted on `challenge`, always included on `401`), `algorithm=<CANON>`, `qop="<comma-joined>"` (if non-empty), `charset=UTF-8` (if enabled), `userhash=true` (if enabled). On `401`, a fresh nonce (`retry_nonce` if given, else auto-generated `"n-0001"`, ...) is registered using the matched nonce's policy (or server defaults if no nonce matched) with `expires_at = now + ttl`.
  - `Authentication-Info` (RFC 7616 §3.5): `rspauth` uses `A2 = f":{auth_uri}"` (or `f":{auth_uri}:{H(response_body)}"` when `qop == "auth-int"` — no HTTP method!). Ordered `", "`-joined fields: `nextnonce="..."` (if provided), then with `qop`: `qop=<qop>, rspauth="<hex>", cnonce="<escaped>", nc=<nc>`; without `qop`: `rspauth="<hex>"`.

## Output Contract

```json
[{
  "name": "basic_digest",
  "valid": true,
  "error": null,
  "results": [
    {"op": "challenge", "nonce": "n1", "expires_at": 1700000300, "algorithm": "MD5", "qop": ["auth"], "www_authenticate": "..."},
    {"op": "verify", "status": 200, "authenticated": true, "user": "alice", "algorithm": "MD5", "qop": "auth", "nc": 1, "stale": false, "reason": "ok", "www_authenticate": null, "authentication_info": "..."},
    {"op": "snapshot", "count": 1, "nonces": [{"nonce": "n1", "algorithm": "MD5", "qop": ["auth"], "last_nc": 1, "issued_at": 1700000000, "expires_at": 1700000300, "expired": false}]}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
