# uuidkit

Zero-dependency Python 3.9 RFC 9562 UUID (v1/v3/v4/v5/v6/v7/v8, Nil/Max) strict validator, big-endian layout decoder, namespace deriver, and monotonic batch verifier.

## Layout

- `uuidkit/__init__.py`, `uuidkit/codec.py`, `uuidkit/ops.py`: Exports `UuidError`, `NAMESPACES`, `parse_uuid`, `inspect_uuid`, `v1_to_v6`, `v6_to_v1`, `derive_named_uuid`, `check_monotonic_batch`, `evaluate_case`.
- `uuid_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_uuid.json`, `strict_rfc9562.json`); `tests/test_uuidkit.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B uuid_check.py fixtures/basic_uuid.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `inspect`: `{"op": "inspect", "value": str}`.
  - `convert`: `{"op": "convert", "direction": "v1_to_v6" | "v6_to_v1", "value": str}`.
  - `derive`: `{"op": "derive", "version": 3 | 5, "namespace": str, "name": str}`.
  - `check_batch`: `{"op": "check_batch", "version": 6 | 7, "values": list[str], "strict"?: bool}` (default `strict: true`).

Schema validation rules (violations return `valid: false` with exit code `1`):
- `case` must be an object with a `list` of `operations`; each `op` must be one of `inspect`, `convert`, `derive`, `check_batch`.
- `inspect.value` and `convert.value` must be `str`; `convert.direction` must be `"v1_to_v6"` or `"v6_to_v1"`.
- `derive.version` must be integer `3` or `5` (not `bool`); `derive.namespace` must be a `str` matching `"DNS"`, `"URL"`, `"OID"`, `"X500"` (case-insensitive) or a valid UUID string; `derive.name` must be `str`.
- `check_batch.version` must be integer `6` or `7` (not `bool`); `check_batch.values` must be `list[str]`; `check_batch.strict` (if present) must be `bool`.

## RFC 9562 Rules Summary

- **Strict input formats**:
  - Accept only three exact forms with no leading or trailing whitespace:
    1. `"hyphenated"`: canonical `8-4-4-4-12` ASCII hex (36 chars, upper/lower case).
    2. `"compact"`: 32 contiguous ASCII hex digits (`[0-9A-Fa-f]{32}`).
    3. `"urn"`: case-insensitive `urn:uuid:` followed immediately by strict `8-4-4-4-12` hyphenated ASCII hex (45 chars total; reject `urn:uuid:` followed by compact 32-hex).
  - Reject braces (`{...}`), wrong segment lengths, invalid hyphens, spaces, non-ASCII hex digits, or extra characters.
  - Canonical outputs: lowercase `8-4-4-4-12` (`canonical`) and 32-char lowercase big-endian hex (`hex`).
- **Nil & Max UUIDs (§5.9, §5.10)**:
  - All zeros (`00000000-0000-0000-0000-000000000000`): `special: "nil"`, `variant: "nil"`, `version: 0`, `rfc9562_valid: true`, `fields: null`.
  - All ones (`ffffffff-ffff-ffff-ffff-ffffffffffff`): `special: "max"`, `variant: "max"`, `version: 15`, `rfc9562_valid: true`, `fields: null`.
- **Variant & Version bits (§4.1, §4.2)**:
  - For all other 16-byte big-endian values, inspect byte 8 (`b8`):
    - `0xxx` (`(b8 & 0x80) == 0x00`) -> `variant: "ncs"`.
    - `10xx` (`(b8 & 0xC0) == 0x80`) -> `variant: "rfc9562"`.
    - `110x` (`(b8 & 0xE0) == 0xC0`) -> `variant: "microsoft"`.
    - `111x` (`(b8 & 0xE0) == 0xE0`) -> `variant: "future"`.
  - Non-`rfc9562` variants have `version: null`, `rfc9562_valid: false`, `fields: null`.
  - For `variant == "rfc9562"`, `version = (raw[6] >> 4) & 0x0F`. `rfc9562_valid` is `true` iff `version in (1, 3, 4, 5, 6, 7, 8)` (versions `0`, `2`, and `9..15` yield `rfc9562_valid: false`).
- **Time-ordered binary layout extraction (`fields` for valid RFC 9562 v1, v6, v7; `null` for v3/v4/v5/v8)**:
  - Gregorian epoch: `1582-10-15T00:00:00Z` (`GREGORIAN_OFFSET_100NS = 122192928000000000` ticks before Unix epoch `1970-01-01T00:00:00Z`).
  - **v1 (§5.1)**: `time_low` (`raw[0:4]` uint32), `time_mid` (`raw[4:6]` uint16), `time_hi` (`((raw[6] & 0x0F) << 8) | raw[7]` uint12), `timestamp_100ns = (time_hi << 48) | (time_mid << 32) | time_low`, `unix_ms = (timestamp_100ns - 122192928000000000) // 10000`, `utc_iso` (`YYYY-MM-DDTHH:MM:SS.fffffffZ`, exact 100ns 7 fractional digits), `clock_seq = ((raw[8] & 0x3F) << 8) | raw[9]` (14-bit), `node = raw[10:16].hex()`.
  - **v6 (§5.6)**: `time_high` (`raw[0:4]` uint32), `time_mid` (`raw[4:6]` uint16), `time_low` (`((raw[6] & 0x0F) << 8) | raw[7]` uint12), `timestamp_100ns = (time_high << 28) | (time_mid << 12) | time_low`, plus `unix_ms`, `utc_iso` (7 fractional digits), `clock_seq`, `node`.
  - **v7 (§5.7)**: `unix_ts_ms` (`raw[0:6]` uint48), `utc_iso` (`YYYY-MM-DDTHH:MM:SS.fffZ`, exact 3 ms fractional digits), `rand_a = ((raw[6] & 0x0F) << 8) | raw[7]` (12-bit), `rand_b_hex` (16-char lowercase hex of the 62-bit big-endian integer `int.from_bytes(raw[8:16], "big") & ((1 << 62) - 1)`).
- **Lossless v1 <-> v6 conversion (`convert`)**:
  - Validates input syntax, `rfc9562` variant, and source version (`1` for `v1_to_v6`, `6` for `v6_to_v1`); failures return `ok: false` with `reason: "invalid_syntax"` or `"version_mismatch"`.
  - Reorders the 60-bit Gregorian timestamp between v1 and v6 big-endian layouts while preserving variant bits, `clock_seq`, and `node`, flipping version between `1` and `6`, and verifying `roundtrip_ok: true`.
- **Deterministic v3 (MD5) & v5 (SHA-1) derivation (`derive`)**:
  - Standard namespaces: `DNS = 6ba7b810-9dad-11d1-80b4-00c04fd430c8`, `URL = 6ba7b811-9dad-11d1-80b4-00c04fd430c8`, `OID = 6ba7b812-9dad-11d1-80b4-00c04fd430c8`, `X500 = 6ba7b814-9dad-11d1-80b4-00c04fd430c8`, plus any valid UUID string.
  - Digest `namespace_16_bytes + name.encode("utf-8")` with MD5 (v3) or SHA-1 truncated to 16 bytes (v5), set version nibble `(b[6] & 0x0F) | (version << 4)` and RFC 9562 variant `(b[8] & 0x3F) | 0x80`.
- **Time-ordered monotonic batch verification (`check_batch`)**:
  - Every element must parse validly, use `rfc9562` variant, and match declared `version` (`6` or `7`); otherwise return `ok: false`, `reason: "invalid_syntax"` or `"version_mismatch"`, and first `bad_index`.
  - Compares consecutive elements by 16-byte big-endian unsigned byte order: `strict: true` requires `prev < curr` (recording `kind: "duplicate"` on equality and `"out_of_order"` on decrease); `strict: false` allows equality and flags only `"out_of_order"`.
  - Outputs `sorted_canonical` (sorted ascending by 16-byte big-endian bytes) and `span_ms = max_ms - min_ms` (`null` for empty batch).

## Output Contract

```json
[{
  "name": "basic_uuid",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "inspect", "ok": true, "input_format": "hyphenated",
      "canonical": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
      "hex": "f47ac10b58cc4372a5670e02b2c3d479",
      "special": null, "variant": "rfc9562", "version": 4,
      "rfc9562_valid": true, "fields": null
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
