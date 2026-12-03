# cspolicy

Zero-dependency Python 3.9 W3C Content Security Policy Level 3 (CSP3) multi-policy intersection parser, directive fallback & source matcher, `'strict-dynamic'` propagation engine, and enforce / report-only violation evaluator.

## Layout

- `cspolicy/__init__.py`, `cspolicy/parser.py`, `cspolicy/evaluator.py`: Exports `CSPError`, `parse_policy`, `parse_policies`, `parse_origin`, `parse_url`, `normalize_source`, `FALLBACK_CHAINS`, `KNOWN_DIRECTIVES`, `resolve_effective_directive`, `source_matches`, `evaluate_resource`, `evaluate_case`.
- `csp_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_csp.json`, `strict_csp3.json`); `tests/test_cspolicy.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B csp_check.py fixtures/basic_csp.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `parse`: `{"op": "parse", "policies": str | list[str | {"header": str, "disposition"?: "enforce" | "report-only"}]}`.
  - `evaluate`: `{"op": "evaluate", "document_origin": str, "policies": ..., "requests": [dict, ...]}`.

Each request object in `evaluate.requests`:
- `id` (required unique non-empty `str`), `directive` (required known CSP directive name, case-insensitive).
- `inline` (optional strict `bool`, default `false`).
- `url` (`str`, required when `inline` is `false`; may be absolute URL or rooted path `/...` resolved against `document_origin`; optional/`null` when `inline` is `true`).
- `nonce` (optional `str` or `null`), `hashes` (optional `list[str]`, e.g. `["sha256-..."]`), `content` (optional `str` or `null`; UTF-8 SHA-256/384/512 Base64 digests computed automatically and combined with `hashes`).
- `parser_inserted` (optional strict `bool`, default `true`).

Schema validation (violations raise `CSPError` -> `valid: false`, exit `1`):
- `policies` must be a `str` or `list` of `str` / policy objects with `header` (`str`) and optional `disposition` (`"enforce"` or `"report-only"`).
- `document_origin` must be a valid `http`/`https`/`ws`/`wss` origin `scheme://host[:port]` with no path, query, or fragment and valid port `1..65535`.
- `requests` must be a non-empty `list` with unique non-empty `id`, known `directive`, strict `bool` flags, valid `url` when `inline` is `false`, and valid types for `nonce`/`hashes`/`content`.

## W3C CSP3 Rules Summary

- **Multi-Policy Parsing & Duplicate Directives (§2.2 / §3.1)**:
  - Comma-separated headers (`str`) and arrays (`list`) are expanded into an ordered list of policies (ignoring blank policy entries; each policy object's `header` also splits on commas and inherits its `disposition`, defaulting to `"enforce"`).
  - Within each policy, split on `;`, ignore blank segments, split tokens on ASCII whitespace, and lowercase the directive name.
  - **Duplicate directives in the same policy**: Keep ONLY the **first** occurrence of a directive name and ignore all subsequent duplicates in that same policy.
  - Source token normalization: keywords (`'none'`, `'self'`, `'unsafe-inline'`, `'unsafe-eval'`, `'strict-dynamic'`) are lowercased; `'nonce-<val>'` and `'sha256/384/512-<val>'` lowercase their keyword/algorithm prefix while preserving `<val>` case; scheme sources (`https:`) are lowercased; host sources lowercase scheme and host while preserving path case.
- **Directive Fallback Chains (§6.1 / §6.2)**:
  - `script-src-elem` -> `["script-src-elem", "script-src", "default-src"]`
  - `script-src-attr` -> `["script-src-attr", "script-src", "default-src"]`
  - `script-src` -> `["script-src", "default-src"]`
  - `style-src-elem` -> `["style-src-elem", "style-src", "default-src"]`
  - `style-src-attr` -> `["style-src-attr", "style-src", "default-src"]`
  - `style-src` -> `["style-src", "default-src"]`
  - `img-src`, `connect-src`, `font-src`, `media-src`, `object-src`, `child-src` -> `[<directive>, "default-src"]`
  - `frame-src` -> `["frame-src", "child-src", "default-src"]`
  - `worker-src` -> `["worker-src", "child-src", "script-src", "default-src"]`
  - `default-src` -> `["default-src"]`
  - **No fallback to `default-src`**: `base-uri`, `form-action`, and `frame-ancestors` NEVER fall back to `default-src` (chain is `[<directive>]` only).
  - If no directive in the fallback chain is present in a policy, that policy imposes no restriction (passes). An existing effective directive with an empty source list blocks all loads.
- **Source Expression Matching (§6.7.2)**:
  - Default ports: `http: 80`, `https: 443`, `ws: 80`, `wss: 443`, `ftp: 21`. URL path matching ignores `?query` and `#fragment`; empty network URL path defaults to `"/"`.
  - **`'none'`**: Exclusive denial — if `'none'` appears anywhere in the effective directive's source list, that policy denies the request (with `strict_dynamic_active: false`).
  - **`'self'`**: Matches same origin (scheme, host, normalized port) AND secure upgrades `http -> https` and `ws -> wss` for the same host when both use default ports (`80 -> 443`) or identical explicit ports. Never permits downgrades (`https -> http`, `wss -> ws`) or non-network schemes.
  - **Bare wildcard `*`**: Matches network schemes (`http`, `https`, `ws`, `wss`), and does **not** match `data:`, `blob:`, `javascript:`, or `filesystem:`.
  - **Scheme source (`https:`, `data:`, `blob:`, etc.)**: Case-insensitive match; `http:` also matches `https:` and `ws:` also matches `wss:` (never downgrade `https:` to `http:`).
  - **Host source (`[scheme://][*.]host[:port][path]`)**:
    - Scheme: if explicit, must match target (with `http -> https` / `ws -> wss` upgrade); if omitted, inherits `document_origin` scheme (with the same secure upgrade only).
    - Host: `*.example.com` matches subdomains (`a.example.com`, `a.b.example.com`) and NEVER matches the bare domain `example.com`. Exact host requires equality.
    - Port: `:*` matches any port; explicit `:N` requires exact port `N`; omitted port requires target port to equal the **target scheme's default port**.
    - Path (case-sensitive): omitted path matches any path; path ending with `/` matches prefix (`target_path.startswith(expr_path)`); path without trailing `/` requires **exact** equality (`target_path == expr_path`).
- **Nonce, Hash, `'unsafe-inline'`, and `'strict-dynamic'` Propagation (§6.7.2 / §4.2)**:
  - Valid nonce tokens match `^'nonce-([A-Za-z0-9+/=_-]+)'$`; valid hash tokens match `^'(sha256|sha384|sha512)-([A-Za-z0-9+/=_-]+)'$`. Nonce and hash matching apply to script and style directives (`script-src*`, `style-src*`).
  - If a request's `nonce` or any digest (from `hashes` or computed from `content`) matches the policy's effective directive, the policy allows the request.
  - **`'strict-dynamic'`**: Active when the requested directive is `script-src` or `script-src-elem`, `'strict-dynamic'` is in the effective directive's source list, and `'none'` is absent (`strict_dynamic_active: true`). When active, all host sources, scheme sources, `*`, `'self'`, and `'unsafe-inline'` are ignored for that policy; only requests with a matching nonce/hash OR dynamically injected non-inline scripts (`inline: false` and `parser_inserted: false`) are allowed.
  - When `'strict-dynamic'` is not active: an `inline: true` request is allowed iff `'unsafe-inline'` is present AND the effective directive contains **no** valid `'nonce-...'` or `'sha256/384/512-...'` token. An `inline: false` request is allowed iff at least one source expression matches `url`.
- **Multi-Policy Logical Intersection & `report-only`**:
  - Every policy is evaluated independently (logical intersection: all `enforce` policies must pass for the request to be allowed).
  - All violated policies are collected in policy index order in `violations`: `{"policy_index": int, "disposition": "enforce" | "report-only", "effective_directive": str, "strict_dynamic_active": bool}`.
  - `enforced_violations` lists indices of violated `enforce` policies; `report_only_violations` lists indices of violated `report-only` policies.
  - `blocked` is `len(enforced_violations) > 0`; `allowed` is `not blocked` (so `report-only` violations are recorded without blocking).

## Output Contract

```json
[{
  "name": "basic_csp",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "evaluate",
      "policy_count": 1,
      "decisions": [
        {
          "id": "s1",
          "directive": "script-src",
          "allowed": true,
          "blocked": false,
          "enforced_violations": [],
          "report_only_violations": [],
          "violations": []
        }
      ]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
