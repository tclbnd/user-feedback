# sfvcodec

Zero-dependency Python 3.9 RFC 8941 / RFC 9651 HTTP Structured Field Values parser, validator, and canonical serializer.

## Layout

- `sfvcodec/__init__.py`, `sfvcodec/codec.py`: Exports `SfvError`, `parse_field`, `serialize_field`, `roundtrip_field`, `evaluate_case`.
- `sfv_check.py`: CLI entry point; `fixtures/`: JSON cases; `tests/test_sfvcodec.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B sfv_check.py fixtures/basic_headers.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `parse`: `{"op": "parse", "field_type": "list"|"dictionary"|"item", "raw": str}` or `"lines": [str, ...]` (mutually exclusive; `lines` are joined with `", "`, and `[]` equals `""`). Supplying neither, or both, is an error.
  - `serialize`: `{"op": "serialize", "field_type": "list"|"dictionary"|"item", "value": <AST>}`.
  - `roundtrip`: `{"op": "roundtrip", "field_type": "list"|"dictionary"|"item", "raw": str}` (or `"lines": [str, ...]`). Parses, canonically serializes, re-parses, and verifies AST & canonical string idempotence.

## Typed AST Model

- **Bare Item**: `{"type": <type>, "value": <val>}` where `<type>` is one of:
  - `"integer"`: `int` in `-999999999999999..999999999999999` (`-0` normalized to `0`).
  - `"decimal"`: canonical decimal `str` (e.g. `"0.0"`, `"1.5"`, `"-12.345"`); `serialize` also accepts `int`/`float`/`str` decimal inputs and applies IEEE 754 Round-Half-to-Even to 3 fractional digits before enforcing the 12-digit integer limit and `-0.0 -> "0.0"`.
  - `"string"`: decoded ASCII `str` (`0x20..0x7E` only).
  - `"token"`: `str` starting with `ALPHA / "*"` followed by `tchar / ":" / "/"`.
  - `"binary"`: canonical standard RFC 4648 Base64 `str` (`""` for empty `::`; strict `A-Za-z0-9+/=`, length multiple of 4, valid `=` padding, zero unused trailing bits).
  - `"boolean"`: `bool` (`?1` / `?0`).
  - `"date"`: RFC 9651 Unix timestamp `int` in `-999999999999999..999999999999999` (`@-0` normalized to `0`).
  - `"display_string"`: RFC 9651 decoded Unicode `str` (`%"..."` with lowercase `%hh` strict UTF-8 encoding/decoding; backslash `\` is literal).
- **Item**: `{"kind": "item", "value": <BareItem>, "params": [[key, <BareItem>], ...]}`.
- **Inner List**: `{"kind": "inner_list", "items": [<Item>, ...], "params": [[key, <BareItem>], ...]}`.
- **Top-level `value`**:
  - `item`: `<Item>`.
  - `list`: `[<Item | InnerList>, ...]`.
  - `dictionary`: `[[key, <Item | InnerList>], ...]` (ordered; duplicate keys overwrite value in place preserving first-seen key order).

## RFC 8941 / RFC 9651 Rules Summary

- **ASCII & whitespace**: Only ASCII input (`<= 0x7F`). Top-level allows leading/trailing SP (`0x20`) only (rejects leading/trailing `\t`, trailing commas, empty elements, and extra trailing text). Empty/SP-only input is empty for `list`/`dictionary` and invalid for `item`. List/dictionary commas allow OWS (SP/`\t`) around `,`; inner lists and `;` parameters allow SP only (reject `\t`); `=` forbids surrounding whitespace. Quoted strings and display strings are scanned character by character, so commas and semicolons inside them never split members.
- **Keys & canonicalization**: Keys start with `a-z / "*"` and continue with `a-z / 0-9 / "_" / "-" / "." / "*"` (uppercase rejected). Duplicate keys in dictionaries and parameters overwrite existing values in place while keeping first-seen order (both in `parse` and `serialize`). Canonical serialization omits `=?1` for boolean `true` parameter values (`;k`) and bare boolean `true` dictionary members (`k` or `k;p=1`), while retaining `?1` for top-level items and inner-list items.

## Output Contract

```json
[{
  "name": "basic_headers",
  "valid": true,
  "error": null,
  "results": [
    {"op": "parse", "field_type": "dictionary", "value": [["max-age", {"kind": "item", "value": {"type": "integer", "value": 60}, "params": []}]], "canonical": "max-age=60"},
    {"op": "serialize", "field_type": "item", "canonical": "cache-hit;ttl=30"},
    {"op": "roundtrip", "field_type": "item", "canonical": "3.25;unit=\"sec\"", "idempotent": true, "value": {"kind": "item", "value": {"type": "decimal", "value": "3.25"}, "params": [["unit", {"type": "string", "value": "sec"}]]}}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
