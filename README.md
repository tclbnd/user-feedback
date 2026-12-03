# fwdchain

Zero-dependency Python 3.9 RFC 7239 `Forwarded` and `X-Forwarded-For/Proto/Host` trusted proxy chain resolver with IPv6 and port normalization.

## Layout

- `fwdchain/__init__.py`, `fwdchain/parsing.py`, `fwdchain/resolver.py`: Exports `ForwardError`, `SchemaError`, `parse_node`, `parse_peer`, `parse_forwarded`, `parse_xff`, `validate_proto`, `validate_host`, `resolve_chain`, `evaluate_operation`, `evaluate_case`.
- `fwd_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_chain.json`, `strict_rfc7239.json`); `tests/test_fwdchain.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B fwd_check.py fixtures/basic_chain.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases pass schema validation, `1` if any fails schema validation or file read, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `resolve`: `{"op": "resolve", "peer": str, "headers": dict, "trusted_proxies": list[str], "header_policy"?: "prefer_forwarded"|"strict_no_conflict"|"forwarded_only", "max_hops"?: int}` (defaults: `header_policy="prefer_forwarded"`, `max_hops=16`).

Header lookup is case-insensitive (`str` or `list[str]`); duplicate header keys differing only by case within one `headers` object fail schema validation. Each entry in `trusted_proxies` must be a valid IPv4/IPv6 CIDR or single IP (`ipaddress.ip_network(..., strict=False)`). Invalid schemas (non-dict case, missing/empty `operations`, unknown `op`, non-string `peer`, non-dict `headers`, case-colliding header keys, non-string header values, invalid CIDR in `trusted_proxies`, invalid `header_policy`, `max_hops < 1` or bool) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 7239 & Proxy Chain Rules Summary

- **Direct `peer` validation**: Accepts IPv4, `IPv4:port`, bare IPv6, `[IPv6]`, and `[IPv6]:port` (strict decimal IPv4 octets without leading zeros, compressed lowercase IPv6, numeric port `1..65535` without leading zeros). Invalid peer fails with `INVALID_PEER`.
- **RFC 7239 `Forwarded` lexical rules & multi-header merging**: Multiple `Forwarded` header values (`list[str]`) are merged in order as comma-separated elements. Splitting on `,` (elements) and `;` (parameters) respects double-quoted strings and `\"` / `\\` escapes. Empty elements, empty parameter pairs, unterminated quotes, or invalid token names yield `MALFORMED_FORWARDED`. Parameter names are case-insensitive and normalized to lowercase; duplicate parameter names within the same element (e.g., `for=...;For=...`) yield `DUPLICATE_PARAM`.
- **Node identifiers & IPv6/port normalization (RFC 7239 §6)**:
  - In `Forwarded` (`for` / `by`), any value containing `:` or `[` (including `IPv4:port`, `[IPv6]`, `[IPv6]:port`, `_obf:port`) must be double-quoted, and IPv6 addresses must be bracketed (`"[2001:db8::1]"` or `"[2001:db8::1]:4711"`); bare or unquoted IPv6 or unquoted `host:port` yields `MALFORMED_NODE`.
  - Valid node forms: IPv4 (`kind="ipv4"`), bracketed IPv6 (`kind="ipv6"`, compressed lowercase), `unknown` (case-insensitive, normalized `"unknown"`, `kind="unknown"`, `ip=null`, port disallowed), and `_obfuscated` matching `^_[A-Za-z0-9._-]+$` (`kind="obfuscated"`, `ip=null`, optional numeric `1..65535` or `_obfport` port). Malformed IP literals (e.g. `999.0.0.1`, `10.0.0.01`, `[2001:db8:::1]`) yield `INVALID_IP`; illegal ports or disallowed node syntax yield `MALFORMED_NODE`.
  - In `X-Forwarded-For`, entries are comma-separated IPv4, `IPv4:port`, bare IPv6, `[IPv6]`, or `[IPv6]:port` (empty or malformed entries yield `INVALID_IP`).
- **`proto` & `host` validation**: `proto` is case-insensitive and allows only `"http"` or `"https"` (`INVALID_PROTO`). `host` accepts lowercase-normalized hostnames (non-empty dot-separated labels `1..63` chars of `[A-Za-z0-9-]` without leading/trailing `-`, total length `<= 253`, non-numeric TLD unless valid IPv4), IPv4, or compressed `[IPv6]`, plus optional port `1..65535` without leading zeros (`INVALID_HOST`).
- **Right-to-left CIDR stripping & anti-spoofing**:
  - If `peer` IP is not in `trusted_proxies`, all forwarding headers are ignored and the client resolves directly to `peer` (`source="peer"`, `trusted_hops=0`, `stripped_proxies=[]`, `chain=[]`, `proto=null`, `host=null`).
  - If `peer` is trusted and a forwarding chain `[h_0, ..., h_{n-1}]` is selected, first enforce `n <= max_hops` (`TOO_MANY_HOPS`) and validate elements (in `Forwarded`, every element encountered must include `for`, else `MISSING_FOR`). Start `stripped_proxies = [peer_ip]` and scan `i` from `n - 1` down to `0`: while `h_i` is an IPv4/IPv6 in `trusted_proxies` and `i > 0`, append `h_i`'s IP to `stripped_proxies` and continue left. Stop at the first untrusted IP, `unknown`, `_obfuscated`, or when `i == 0` (if every hop is trusted, keep the leftmost valid source `h_0`). Set `trusted_hops = len(stripped_proxies)`.
  - Effective `proto` and `host` for `Forwarded` are taken from the selected hop `k` (or the nearest hop to its right `k+1..n-1` that specifies them). For `X-Forwarded-Proto` / `X-Forwarded-Host`, comma-separated values `vals` of length `m` select index `idx = m - (n - k)` if `0 <= idx < m` else `0` (covering single-value and per-hop aligned headers).
- **Precedence & conflict policies**:
  - `"prefer_forwarded"` (default): Use `Forwarded` when present; otherwise fall back to `X-Forwarded-For` (plus `X-Forwarded-Proto`/`X-Forwarded-Host`). If neither is present, resolve to `peer`.
  - `"forwarded_only"`: Use `Forwarded` only; ignore all `X-Forwarded-*` headers.
  - `"strict_no_conflict"`: When `peer` is trusted and both `Forwarded` and any `X-Forwarded-*` header are present, validate both and reject with `HEADER_CONFLICT` if resolved client IP differs (or `Forwarded` yields non-IP while `X-Forwarded-For` yields an IP), or if both supply `proto` or `host` with different normalized values.

## Output Contract

```json
[{
  "name": "basic_chain",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "resolve",
      "ok": true,
      "error_code": null,
      "error": null,
      "source": "forwarded",
      "client_ip": "198.51.100.17",
      "client_identifier": "198.51.100.17",
      "client_kind": "ipv4",
      "client_port": null,
      "proto": "https",
      "host": "api.example.com",
      "peer_ip": "10.0.0.5",
      "trusted_hops": 1,
      "stripped_proxies": ["10.0.0.5"],
      "chain": [
        {
          "for": {"ip": "198.51.100.17", "identifier": "198.51.100.17", "kind": "ipv4", "port": null},
          "by": null,
          "proto": "https",
          "host": "api.example.com"
        }
      ]
    }
  ]
}]
```

Protocol rejection returns `ok: false`, non-null `error_code` and `error`, and null/empty resolution fields (`source: null`, `client_ip: null`, `client_identifier: null`, `client_kind: null`, `client_port: null`, `proto: null`, `host: null`, `peer_ip: null`, `trusted_hops: 0`, `stripped_proxies: []`, `chain: []`).
