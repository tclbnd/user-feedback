# cidrmesh

Zero-dependency Python 3.9 RFC 4632 / RFC 4291 / RFC 5952 dual-stack CIDR parser, Longest-Prefix-Match (LPM) route table with IPv4-mapped IPv6 policy, minimal supernet aggregator, and CIDR exclusion engine.

## Layout

- `cidrmesh/__init__.py`, `cidrmesh/addr.py`, `cidrmesh/routing.py`: Exports `CidrMeshError`, `parse_address`, `format_address`, `parse_cidr`, `lookup_routes`, `summarize_cidrs`, `exclude_cidrs`, `evaluate_case`.
- `cidr_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_routes.json`, `strict_rfc4632_4291.json`); `tests/test_cidrmesh.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cidr_check.py fixtures/basic_routes.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any case fails schema/read validation, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse_cidr`: `{"op": "parse_cidr", "cidr": str, "strict_host_bits"?: bool}` (default `strict_host_bits=true`).
  - `lookup`: `{"op": "lookup", "routes": list[dict], "queries": list[str], "strict_host_bits"?: bool, "ipv4_mapped_policy"?: str}`. Each route has unique non-empty `id` (`str`), `cidr` (`str`), `action` (`"allow"` or `"deny"`), optional `metric` (non-bool `int`, default `0`), and optional `next_hop` (`str | null`, default `null`). `ipv4_mapped_policy` is `"separate"` (default) or `"map_to_ipv4"`.
  - `summarize`: `{"op": "summarize", "cidrs": list[str], "strict_host_bits"?: bool}`.
  - `exclude`: `{"op": "exclude", "include": list[str], "exclude": list[str], "strict_host_bits"?: bool}`.

Invalid case schemas (unknown `op`, non-bool `strict_host_bits`, invalid `ipv4_mapped_policy`, duplicate or empty route `id`, invalid route `action`, bool/non-int `metric`, non-str `next_hop`, non-list `routes`/`queries`/`cidrs`/`include`/`exclude` or non-str elements) produce `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 4632 / RFC 4291 / RFC 5952 Rules Summary

- **Strict IPv4 & IPv6 syntax (`parse_address` / `format_address`)**:
  - Leading/trailing whitespace and zone indices (`%eth0`) are invalid (`INVALID_ADDRESS`).
  - **IPv4**: Exactly 4 dot-separated decimal octets (`0..255`). Leading zeros (`010.0.0.1`, `10.00.0.1`, `00.0.0.0`), signs, and shorthand forms (`10.1`) are strictly rejected (`INVALID_ADDRESS`).
  - **IPv6**: 8 16-bit hex groups (1–4 hex digits each), optionally embedding a strict IPv4 address as the final 32 bits (2 groups, only at the end). At most one `::` is allowed (double `::` such as `2001::db8::1` or `:::` is rejected). When `::` is present it must compress at least one full 16-bit zero group (so `1:2:3:4:5:6:7::8` is rejected).
  - **RFC 5952 canonical formatting**: IPv4 in canonical dotted-decimal; all IPv6 addresses and IPv6 CIDR networks in lowercase RFC 5952 hexadecimal compression (strip leading zeros per group; compress the longest contiguous run of `>= 2` zero groups, leftmost on ties; never compress a single `:0:` group; e.g. `::ffff:192.0.2.1` formats as `::ffff:c000:201`).
- **Strict CIDR parsing (`parse_cidr`)**:
  - Requires `<address>/<length>` with exactly one `/`. `<length>` must be canonical decimal (`0` or `[1-9][0-9]*`, no leading zeros like `/08`, no signs) within `0..32` (IPv4) or `0..128` (IPv6); otherwise fails with `INVALID_PREFIX` (bad address syntax fails with `INVALID_ADDRESS`).
  - When `strict_host_bits=true` (default), non-zero host bits (e.g. `10.0.0.1/24`, `2001:db8::1/64`) fail with `NON_ZERO_HOST_BITS`. When `strict_host_bits=false`, host bits are masked off to the network address.
  - `is_ipv4_mapped` is `true` iff `version == 6`, `prefix_len >= 96`, and the top 96 bits equal `0x00000000000000000000FFFF` (`::ffff:0:0/96`). In that case `mapped_ipv4` is `"<ipv4>/<prefix_len - 96>"`, otherwise `null`.
- **Dual-stack LPM lookup & IPv4-mapped policy (`lookup_routes`)**:
  - If any route `cidr` fails CIDR parsing, the `lookup` operation returns `ok: false` with its `error_code` and `matches: []`.
  - Each query in `queries` must be a bare IPv4 or IPv6 address (no `/`). Invalid queries produce per-query `ok: false, error_code: "INVALID_ADDRESS"` without aborting other queries.
  - **IPv4-mapped IPv6 policy**:
    - `"separate"` (default): dual stacks stay strictly isolated; `::ffff:192.0.2.1` queries only IPv6 routes (`effective_version: 6`, `effective_address: "::ffff:c000:201"`), never matching IPv4 routes.
    - `"map_to_ipv4"`: any IPv6 query inside `::ffff:0:0/96` is mapped to its embedded IPv4 address (`effective_version: 4`, `effective_address: "192.0.2.1"`) and evaluated exclusively against IPv4 routes (bypassing IPv6 routes including `::ffff:0:0/96` and `::/0`). Non-mapped IPv6 addresses (including deprecated IPv4-compatible `::192.0.2.1` and NAT64 `64:ff9b::192.0.2.1`) remain on the IPv6 route table.
  - **LPM tie-breaking**: Among matching routes of `effective_version`, pick the minimum tuple `(-prefix_len, metric, insert_index)` — longest prefix wins, then lowest `metric`, then earliest route in `routes`. No match returns `matched: false, action: "no_match"`.
- **Minimal supernet summarization (`summarize_cidrs`)**:
  - Parses all input CIDRs (returning `ok: false` on first invalid CIDR).
  - Separately for IPv4 and IPv6, merges duplicate, overlapping, contained, and recursively adjacent aligned sibling pairs (even/odd aligned power-of-two blocks) into the unique minimal set of canonical CIDRs sorted ascending. Adjacent unaligned blocks (e.g. `10.0.1.0/24` + `10.0.2.0/24`) are never merged. Combined `cidrs` lists IPv4 networks first, then IPv6 networks.
- **CIDR exclusion difference (`exclude_cidrs`)**:
  - Parses `include` and `exclude` CIDRs (returning `ok: false` on first invalid CIDR).
  - Separately per address family, computes `union(include) \ union(exclude)` and emits the exact minimal canonical CIDR cover (sorted ascending, IPv4 before IPv6).

## Output Contract

```json
[{
  "name": "basic_routes",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse_cidr", "ok": true, "version": 4, "network": "10.0.0.0/24",
      "prefix_len": 24, "first_address": "10.0.0.0", "last_address": "10.0.0.255",
      "address_count": 256, "is_ipv4_mapped": false, "mapped_ipv4": null, "error_code": null
    },
    {
      "op": "lookup", "ok": true, "ipv4_mapped_policy": "separate", "error_code": null,
      "matches": [{
        "query": "10.0.0.5", "ok": true, "effective_version": 4, "effective_address": "10.0.0.5",
        "matched": true, "route_id": "r1", "cidr": "10.0.0.0/24", "prefix_len": 24,
        "action": "allow", "metric": 10, "next_hop": "10.0.0.1", "error_code": null
      }]
    },
    {
      "op": "summarize", "ok": true, "input_count": 2, "output_count": 2,
      "ipv4_cidrs": ["10.0.0.0/24", "10.0.2.0/24"], "ipv6_cidrs": [],
      "cidrs": ["10.0.0.0/24", "10.0.2.0/24"], "error_code": null
    },
    {
      "op": "exclude", "ok": true, "output_count": 1,
      "ipv4_cidrs": ["10.0.2.0/24"], "ipv6_cidrs": [],
      "cidrs": ["10.0.2.0/24"], "error_code": null
    }
  ]
}]
```

Failed CIDR/address checks keep `valid: true` at case level and return `ok: false` with deterministic `error_code` (`INVALID_ADDRESS`, `INVALID_PREFIX`, `NON_ZERO_HOST_BITS`).
Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
