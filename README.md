# bearerauth

Zero-dependency Python 3.9 RFC 6750 / RFC 8707 OAuth 2.0 Bearer token extraction, verification, scope arbitration, and `WWW-Authenticate` challenge generator.

## Layout

- `bearerauth/__init__.py`, `bearerauth/extract.py`, `bearerauth/authorize.py`: Exports `BearerConfigError`, `is_valid_b64token`, `extract_bearer_token`, `build_www_authenticate`, `verify_token`, `authorize_request`, `evaluate_case`.
- `bearer_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_bearer.json`, `strict_rfc6750.json`); `tests/test_bearerauth.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B bearer_check.py fixtures/basic_bearer.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `extract`: `{"op": "extract", "request": dict, "policy"?: dict}`. Runs RFC 6750 three-channel extraction and mutual-exclusion checks.
  - `authorize`: `{"op": "authorize", "request": dict, "token_store"?: dict, "policy"?: dict}`. Extracts the token, verifies signature/revocation/`nbf`/`exp`/RFC 8707 `aud`, checks `required_scopes`, and produces the structured decision and `WWW-Authenticate` header.

`request` fields:
- `method` (`str`, non-empty HTTP method token, normalized uppercase).
- `headers` (`dict`, case-insensitive HTTP token keys, values `str` or `list[str]`; duplicate keys differing only by case raise `BearerConfigError`).
- `query` (optional `str`, default `""`; leading `?` is stripped if present).
- `body` (optional `str`, default `""`).

`policy` fields (all optional, strictly typed; `bool` is never accepted as `int`):
- `realm` (`str`, default `"api"`, must not contain ASCII control chars `< 0x20` or `0x7f`).
- `allow_form` (`bool`, default `true`).
- `allow_query` (`bool`, default `true`).
- `resource` (`str | null`, default `null`): RFC 8707 canonical resource indicator URI required to appear in token `aud`.
- `required_scopes` (`list[str]`, default `[]`): each item must match RFC 6749 §3.3 `scope-token` (`^[\x21\x23-\x5B\x5D-\x7E]+$`).
- `scope_challenge_mode` (`"required"` | `"missing"`, default `"required"`): controls whether `WWW-Authenticate` `scope="..."` lists all deduplicated `required_scopes` or only `missing_scopes` (preserving `required_scopes` order).
- `now` (`int`, default `0`): current Unix timestamp in seconds.
- `clock_skew` (`int >= 0`, default `0`): allowed clock skew in seconds.
- `hmac_secret` (`str | null`, default `null`): shared secret for verifying compact HMAC-SHA256 tokens (`<b64url_payload>.<b64url_sig>` or 3-part HS256 JWT `<b64url_hdr>.<b64url_payload>.<b64url_sig>`).
- `revoked_tokens` (`list[str]`, default `[]`), `revoked_jtis` (`list[str]`, default `[]`).

`token_store` (optional `dict[str, dict]`): maps raw token string to record `{sub?: str, scopes?: list[str]|str, aud?: str|list[str], exp?: int|null, nbf?: int|null, jti?: str|null, revoked?: bool, signature_valid?: bool}`.

Invalid schemas (bad types, duplicate header names differing by case, invalid `realm` control chars, invalid `scope-token`, invalid `scope_challenge_mode`, bool/negative `clock_skew`, unknown `op`) return `valid: false` with exit code `1`.

## RFC 6750 & RFC 8707 Rules

- **Channel 1 — `Authorization` header (RFC 6750 §2.1)**:
  - Scheme `Bearer` is matched case-insensitively (`Bearer`, `bearer`, `BEARER`). Non-Bearer schemes (e.g. `Basic ...`, `DPoP ...`) are ignored by this channel.
  - Multiple `Bearer` header values yield `400 invalid_request` (`reason: "multiple_bearer_headers"`).
  - Scheme must be followed by one or more ASCII SP (`0x20`, NOT `\t`), then a valid `b64token` matching `^[A-Za-z0-9._~+/-]+=*$` (no embedded whitespace, no middle `=`, at least one non-`=` char). Empty or malformed credentials yield `400 invalid_request` (`reason: "malformed_bearer_header"`).
- **Channel 2 — Form-encoded body parameter `access_token` (RFC 6750 §2.2)**:
  - Inspected only when `body` is non-empty and the `Content-Type` media type (ignoring parameters, case-insensitive) is `application/x-www-form-urlencoded`.
  - If `access_token` appears in the form body:
    - Methods `GET` and `HEAD` are forbidden -> `400 invalid_request` (`reason: "form_method_not_allowed"`).
    - If `policy.allow_form` is `false` -> `400 invalid_request` (`reason: "form_transport_disabled"`).
    - Repeated `access_token` keys (`>= 2`) -> `400 invalid_request` (`reason: "duplicate_form_token"`).
    - Value failing `b64token` check -> `400 invalid_request` (`reason: "malformed_form_token"`).
- **Channel 3 — URI query parameter `access_token` (RFC 6750 §2.3)**:
  - Parsed from `query` (`parse_qsl(..., keep_blank_values=True)`). If `access_token` appears:
    - If `policy.allow_query` is `false` -> `400 invalid_request` (`reason: "query_transport_disabled"`).
    - Repeated `access_token` keys (`>= 2`) -> `400 invalid_request` (`reason: "duplicate_query_token"`).
    - Value failing `b64token` check -> `400 invalid_request` (`reason: "malformed_query_token"`).
- **Strict mutual exclusion & missing credentials (RFC 6750 §2, §3.1)**:
  - If more than one channel supplies a Bearer/`access_token` credential (even if values are identical), return `400 invalid_request` (`reason: "multiple_methods"`).
  - If zero channels supply credentials, return `401` with `error: null`, `reason: "missing_credentials"`, and `www_authenticate: 'Bearer realm="<escaped_realm>"'` (**must not** include `error` or `scope` parameters).
- **Token verification & RFC 8707 `aud` matching**:
  - Lookup order: if token is in `token_store`, use its record (if `signature_valid` is `false` -> `401 invalid_token`, `reason: "invalid_signature"`). Otherwise if `policy.hmac_secret` is set, verify compact HMAC-SHA256 signature using constant-time comparison and parse JSON claims (failure -> `401 invalid_token`, `reason: "invalid_signature"`). Otherwise -> `401 invalid_token`, `reason: "unknown_token"`.
  - Revocation: if `record.revoked` is `true`, token is in `revoked_tokens`, or `jti` is in `revoked_jtis` -> `401 invalid_token` (`reason: "token_revoked"`).
  - Not-before: if `nbf` is set and `now + clock_skew < nbf` -> `401 invalid_token` (`reason: "token_not_yet_valid"`).
  - Expiration: if `exp` is set and `now - clock_skew >= exp` -> `401 invalid_token` (`reason: "token_expired"`).
  - Resource indicator (RFC 8707): if `policy.resource` is set, token `aud` (normalized to list of strings) must contain an exact case-sensitive match for `policy.resource`; else -> `401 invalid_token` (`reason: "audience_mismatch"`).
- **Scope arbitration & `WWW-Authenticate` formatting (RFC 6750 §3)**:
  - Deduplicate `required_scopes` preserving order; compare against token scopes. If any required scope is missing, return `403 insufficient_scope` (`reason: "insufficient_scope"`) with `missing_scopes` (in `required_scopes` order) and `WWW-Authenticate` containing `scope="<space-joined>"` according to `scope_challenge_mode`.
  - `WWW-Authenticate` always quotes and escapes `\` as `\\` and `"` as `\"` inside quoted-strings:
    - `401` missing credentials: `Bearer realm="<realm>"`
    - `400` / `401` with error: `Bearer realm="<realm>", error="<error>"`
    - `403` insufficient scope: `Bearer realm="<realm>", error="insufficient_scope", scope="<scopes>"`
    - `200` allowed: `www_authenticate: null`.

## Output Contract

```json
[{
  "name": "basic_bearer",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "authorize",
      "allowed": true,
      "status": 200,
      "error": null,
      "reason": "ok",
      "source": "header",
      "sub": "alice",
      "aud": ["https://api.example.com"],
      "granted_scopes": ["orders:read", "orders:write"],
      "missing_scopes": [],
      "www_authenticate": null
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
