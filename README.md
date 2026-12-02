# jwsguard

Zero-dependency Python 3.9 JWS/JWT compact serialization and unencoded payload policy verifier, strictly implementing **RFC 7515 (JWS)**, **RFC 7519 (JWT)**, and **RFC 7797 (JWS Unencoded Payload Option)**.

## Layout

- `jwt_verify.py`: CLI entrypoint.
- `jwsguard/__init__.py`, `jwsguard/verifier.py`: Core verifier exporting `JwsError`, `verify_case`, `verify_token`.
- `fixtures/`: Sample verification cases (`basic_session.json`, `audit_batch.json`).
- `tests/test_jwsguard.py`: `unittest` test suite.

## CLI & Input JSON

```bash
python3 -B jwt_verify.py fixtures/basic_session.json [more_cases.json ...]
python3 -B -m unittest discover -s tests -v
```

Prints a JSON array (one report object per input file, in argument order) to `stdout`. Exits `0` after writing reports, or `2` when invoked with no arguments.

Each input JSON file is a session object:

```json
{
  "name": "basic_session",
  "now": 1700000100,
  "keys": {
    "k-prod-1": {"alg": "HS256", "secret_b64": "c2VjcmV0LWtleS1wcm9kLTAx"}
  },
  "policy": {
    "allowed_algs": ["HS256"],
    "issuer": "auth.example.com",
    "subject": "user-42",
    "audiences": ["orders-api"],
    "leeway": 0,
    "max_age": 3600,
    "require_exp": true,
    "require_jti": false,
    "replay_protection": false,
    "supported_crit": ["b64"]
  },
  "tokens": [
    {"id": "t1", "token": "<compact-jws-or-jwt>", "mode": "jwt"}
  ]
}
```

### Input Fields & Policy Semantics

- `name` (optional `str`): Case name, defaults to file stem.
- `now` (required finite number, non-bool): Current Unix timestamp in seconds.
- `keys` (required `object`): Map of `kid -> {"alg": "HS256"|"HS384"|"HS512" (optional), "secret_b64": "<standard Base64>"}`.
- `policy` (required `object`):
  - `allowed_algs` (optional `[str]`, default `["HS256"]`): Non-empty whitelist subset of `HS256`/`HS384`/`HS512`. Any other name — including `"none"` in any case — is a configuration error.
  - `issuer` (optional `str`): Exact required `iss`.
  - `subject` (optional `str`): Exact required `sub`.
  - `audiences` (optional non-empty `[str]`): Expected audiences; JWT `aud` (string or array of strings) must contain at least one expected audience.
  - `leeway` (optional finite number `>= 0`, default `0`): Clock skew tolerance in seconds.
  - `max_age` (optional finite number `>= 0`, default `null`): When set, `iat` is required and must satisfy `now - iat <= max_age + leeway`.
  - `require_exp` (optional `bool`, default `false`): Require `exp` claim.
  - `require_jti` (optional `bool`, default `false`): Require non-empty string `jti` claim.
  - `replay_protection` (optional `bool`, default `false`): Enable session-scoped `jti` replay detection across `tokens` in order (implies `jti` is required for JWTs). Only tokens that pass all checks are recorded as seen; rejected tokens must never poison the replay cache.
  - `supported_crit` (optional `[str]`, default `["b64"]`): Critical header extension names understood by the verifier.
- `tokens` (required `array`): Ordered list of `{"id": str, "token": str, "mode": "jwt"|"jws"}` (`mode` defaults to `"jwt"`).

### Verification Rules

1. **Compact Serialization & Base64URL (RFC 7515)**: Exactly 3 `.`-separated segments (`header.payload.signature`). Strict unpadded Base64URL for `header`, `signature`, and encoded `payload`: reject `=`, `+`, `/`, whitespace, invalid `len % 4 == 1`, and non-zero trailing padding bits.
2. **Header, Algorithms & HMAC (RFC 7515)**: Strict UTF-8 JSON object without duplicate keys or `NaN`/`Infinity`. Require `alg` in `policy.allowed_algs` (block `"none"` / case variants) and non-empty `kid` matching `keys[kid]` (and `keys[kid].alg` when declared). Verify HMAC with constant-time `hmac.compare_digest`.
3. **Unencoded Payload & `crit` (RFC 7797 & RFC 7515 §4.1.11)**:
   - `crit` must be a non-empty array of unique non-empty strings, must not include standard JWS header names (`alg`, `jku`, `jwk`, `kid`, `x5u`, `x5c`, `x5t`, `x5t#S256`, `typ`, `cty`, `crit`), every listed name must be in `policy.supported_crit` and present in the protected header.
   - `b64`, if present, must be a strict JSON boolean. When `b64` is `false`, `"b64"` must appear in `crit`, and the raw payload (containing no `.`) is signed directly as `header_b64 + "." + raw_payload` (UTF-8 bytes). A `crit` extension name that is listed but absent from the header, or unsupported by policy, fails verification.
4. **JWT Claims (RFC 7519, when `mode == "jwt"`)**: Strict JSON object payload without duplicate keys. NumericDates (`exp`, `nbf`, `iat`) must be finite numbers (never `bool` or string): `now - leeway < exp`, `now + leeway >= nbf`, `iat <= now + leeway`, plus `max_age`, `iss`, `sub`, `aud`, and `jti` replay rules. `aud` comparison is exact (StringOrURI), never a substring test. `jti` must be a string when present, and `replay_protection` implies `jti` is required.

## Output Contract

```json
[{
  "name": "basic_session",
  "valid": true,
  "passed": 1,
  "failed": 0,
  "error": null,
  "results": [
    {
      "id": "t1",
      "valid": true,
      "alg": "HS256",
      "kid": "k-prod-1",
      "b64": true,
      "header": {"alg": "HS256", "typ": "JWT", "kid": "k-prod-1"},
      "claims": {"iss": "auth.example.com", "sub": "user-42", "aud": "orders-api", "exp": 1700003700},
      "payload_text": "...",
      "error": null
    }
  ]
}]
```

- Top-level `valid` is `true` iff there is no top-level config `error`, `results` is non-empty, and all `results[*].valid` are `true`.
- For `mode == "jws"` passing tokens, `claims` is `null` and `payload_text` holds the decoded/raw UTF-8 payload string.
- For failing tokens, `valid` is `false` and `error` is a non-empty explanation string.
