# cookiejarlib

Zero-dependency Python 3.9 RFC 6265bis HTTP Cookie state machine, parser, and security isolation engine.

## Layout

- `cookiejarlib/__init__.py`, `cookiejarlib/parser.py`, `cookiejarlib/engine.py`: Exports `Cookie`, `CookieError`, `CookieJar`, `default_path`, `domain_matches`, `evaluate_case`, `parse_cookie_date`, `parse_request_url`, `parse_set_cookie`, `path_matches`.
- `cookie_eval.py`: CLI entry point; `fixtures/`: JSON cases (`basic_cookie.json`, `security_jar.json`); `tests/test_cookiejar.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cookie_eval.py fixtures/basic_cookie.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `public_suffixes` (optional `list[str]`, defaults to `[]`): additional public suffixes (lowercased, optional single leading `.` stripped; single-label hostnames such as `com` or `localhost` are always treated as public suffixes).
- `operations` (`list`): executed sequentially against one stateful `CookieJar`:
  - `receive`: `{"op": "receive", "url": str, "now": int, "set_cookie": str, "api"?: "http"|"script"}` (default `api`: `"http"`).
  - `send`: `{"op": "send", "url": str, "now": int, "method"?: str, "site_context"?: "same-site"|"cross-site", "top_level"?: bool, "api"?: "http"|"script"}` (defaults: `"GET"`, `"same-site"`, `true`, `"http"`).
  - `snapshot`: `{"op": "snapshot", "now": int}`. Purges expired cookies and returns remaining cookies sorted by `(domain, path, name)`.

Invalid case schema, invalid URLs (must be `http`/`https` with a valid host and optional port `1..65535`, no whitespace/control chars), invalid non-negative integer `now` (rejecting `bool`), unknown `op`, or invalid option values fail the case with `valid: false` and exit code `1`. Protocol-level rejections of individual `Set-Cookie` headers do not fail the case; they return `stored: false, deleted: false, cookie: null`.

## RFC 6265bis Rules Summary

- **`Set-Cookie` parsing**: Reject if UTF-8 length `> 4096` bytes or any control char (`0x00..0x08`, `0x0A..0x1F`, `0x7F`; `0x09` HTAB is allowed OWS). Split `name=value` at first `;` (nameless cookies with no `=` have `name=""`; strip leading/trailing SP/HTAB OWS without stripping quotes; reject empty `name` and empty `value`, or nameless cookies whose value starts case-insensitively with `__Secure-`/`__Host-`). Parse attributes case-insensitively (`Expires`, `Max-Age`, `Domain`, `Path`, `Secure`, `HttpOnly`, `SameSite`); last valid value wins; unknown attributes are ignored.
- **Expiration**: `Max-Age` takes precedence over `Expires`. `Max-Age` must match `^-?[0-9]+$` (ASCII digits only); invalid `Max-Age` is ignored without rejecting the cookie; `<= 0` expires immediately. `Expires` uses RFC 6265 §5.1.1 lenient date parsing (`00..69 -> +2000`, `70..99 -> +1900`, `year >= 1601`, valid calendar date and `HH:MM:SS`); invalid `Expires` is ignored. Cookies with `expiry_time <= now` are expired; receiving an otherwise valid already-expired cookie deletes any existing `(name, domain, path)` entry (`stored: false, deleted: true`).
- **Domain & Path**: Empty `Domain` attribute is ignored. Non-empty `Domain` strips at most one leading `.` and lowercases; trailing `.`, empty labels, and invalid hostnames are rejected. For IPv4/IPv6 request hosts, only an exact IP match is accepted (with `host_only: true`). Public suffixes (single-label names or entries in `public_suffixes`) are rejected unless equal to the request host, in which case `Domain` is downgraded to `host_only: true`. Non-matching domains are rejected. Default path strips the last segment from request URI path per RFC 6265 §5.1.4; missing/empty/non-`/` `Path` falls back to default path. Path matches iff equal, `cookie.path` ends with `/`, or the next char in `request_path` is `/`.
- **Security prefixes & SameSite**: Non-HTTPS origins cannot set `Secure` cookies or overwrite/delete an existing `Secure` cookie. `__Secure-` (case-insensitive) requires `Secure` and HTTPS. `__Host-` (case-insensitive) requires `Secure`, HTTPS, no `Domain` attribute (`host_only: true`), and an explicit `Path=/`. `SameSite` defaults to `"Lax"` (including invalid values); `SameSite=None` requires `Secure` or is rejected. On `cross-site` requests, `Strict` is blocked, `Lax` is sent only on top-level `GET`/`HEAD`, and `None` requires HTTPS.
- **Storage, ordering & `HttpOnly`**: Uniqueness key is `(name, domain, path)`. Overwriting an existing unexpired cookie preserves its original `creation_time` and creation order. `send` orders matches by `len(path)` descending, then `creation_time` ascending (ties resolved by original creation order); nameless cookies serialize as `value` without `=`. `HttpOnly` cookies are hidden from `api="script"` and cannot be created, overwritten, or deleted via `api="script"`.

## Output Contract

```json
[{
  "name": "basic_cookie",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "receive",
      "stored": true,
      "deleted": false,
      "cookie": {
        "name": "session", "value": "abc123", "domain": "api.example.com",
        "host_only": true, "path": "/v1", "secure": true, "http_only": true,
        "same_site": "Lax", "persistent": true, "expiry_time": 1700003600,
        "creation_time": 1700000000
      }
    },
    {
      "op": "send",
      "header": "session=abc123",
      "cookies": [{"name": "session", "value": "abc123", "domain": "api.example.com", "path": "/v1"}]
    },
    {"op": "snapshot", "count": 1, "cookies": []}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
