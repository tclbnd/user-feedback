# tomlcfg

Zero-dependency Python 3.9 strict TOML v1.0.0 configuration parser and typed document evaluator.

## Layout

- `tomlcfg/__init__.py`, `tomlcfg/lexer.py`, `tomlcfg/parser.py`: Exports `TomlError`, `parse_key_path`, `parse_datetime`, `parse_value`, `parse_toml`, `evaluate_case`.
- `toml_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_toml.json`, `strict_toml.json`); `tests/test_tomlcfg.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B toml_check.py fixtures/basic_toml.json [more_cases.json ...]
```

Prints a JSON array (in argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem; non-string `name` is invalid).
- `operations` (required `list` of operation objects):
  - `parse`: `{"op": "parse", "toml": str}`. Parses the TOML document. Returns `{"op": "parse", "ok": true, "data": <typed_tree>}` on valid TOML, or `{"op": "parse", "ok": false, "data": null}` on invalid TOML syntax/semantics.
  - `get`: `{"op": "get", "toml": str, "path": list[str | int]}` (`path` must be a non-empty list of strings and non-negative non-bool ints). Parses the TOML document; if invalid, returns `{"op": "get", "ok": false, "found": false, "value": null}`. If valid, traverses `<typed_tree>` along `path` (string keys into tables, integer indices into arrays) and returns `{"op": "get", "ok": true, "found": true, "value": <node>}` or `{"op": "get", "ok": true, "found": false, "value": null}`.

Invalid schemas (non-object case, missing/non-list `operations`, unknown `op`, non-string `toml`, empty/invalid `path` including `bool` or negative index) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## TOML v1.0.0 Rules Summary

- **Character & Line Rules**: Line endings may be `\n` or `\r\n`; bare `\r` is rejected. Unescaped control characters (`U+0000..U+0008`, `U+000B..U+001F`, `U+007F`) are rejected in comments, keys, and strings (single-line strings also disallow `\n`; tabs `U+0009` are permitted). Statements (headers and key/value pairs) may end only with optional spaces/tabs and an optional `#` comment; trailing tokens on the same line are rejected.
- **Keys & Dotted Paths**:
  - Bare keys match `[A-Za-z0-9_-]+` (non-empty).
  - Basic quoted keys `"..."` support standard escapes (`\b`, `\t`, `\n`, `\f`, `\r`, `\"`, `\\`, `\uXXXX`, `\UXXXXXXXX`) and allow empty key `""`.
  - Literal quoted keys `'...'` perform no escaping and allow empty key `''`.
  - Multiline strings (`"""`, `'''`) are never valid as keys.
  - Dotted keys (`a.b."c.d".'e'`) allow optional spaces/tabs around `.` and create intermediate implicit tables.
- **Table Ownership & Redefinition Rules**:
  - Duplicate keys in the same table (direct or via dotted keys) are rejected.
  - Redefining an explicit `[table]` header is rejected.
  - A table implicitly created by dotted keys (e.g. `a.b = 1`) cannot later be reopened via `[a]`, though defining a sub-table `[a.c]` is allowed.
  - A super-table implicitly created by `[a.b]` may later be explicitly defined via `[a]`, but an already explicitly defined sub-table `[a.b]` cannot be extended via dotted keys (`b.y = 2`) inside `[a]`.
  - Scalars and static arrays cannot be traversed as tables or reopened as `[table]` / `[[array_table]]`.
- **Inline Tables (`{ ... }`)**:
  - Must appear on a single line (no newlines anywhere inside `{ ... }`).
  - Trailing commas (e.g. `{a = 1,}`) are rejected; empty `{}` is valid.
  - Dotted keys inside inline tables (e.g. `{a.b = 1, a.c = 2}`) are allowed with duplicate checking.
  - Once closed, an inline table and all tables nested inside it are permanently sealed: they cannot be reopened via `[t]`, `[t.sub]`, `[[t.arr]]`, nor extended via dotted keys (`t.y = 2`, `t.sub.z = 3`).
- **Array of Tables (`[[...]]`)**:
  - Each `[[products]]` header appends a new table to the array; subsequent keys, sub-tables `[products.meta]`, and nested `[[products.variants]]` target the most recently appended element.
  - Conflicts between `[[name]]` and an existing standard table (`[name]`, dotted table, inline table), static array (`name = []`), or scalar at the same path are rejected (and `[name]` cannot reopen an array of tables).
- **Strings**:
  - Basic `"..."`: single-line; valid escapes `\b`, `\t`, `\n`, `\f`, `\r`, `\"`, `\\`, `\uXXXX` (4 hex digits), `\UXXXXXXXX` (8 hex digits); surrogates (`0xD800..0xDFFF`) and code points `> 0x10FFFF` are rejected; unknown escapes (e.g. `\a`, `\x20`) are rejected.
  - Literal `'...'`: single-line; verbatim content, no escapes.
  - Multiline basic `"""..."""`: strips a single newline (`\n` or `\r\n`) immediately following the opening `"""`; supports line-ending backslash (`\` followed by optional spaces/tabs and a newline, trimming all subsequent spaces, tabs, and newlines up to the next non-whitespace character); allows 1 or 2 unescaped `"` directly before the closing `"""`.
  - Multiline literal `'''...'''`: strips a single newline (`\n` or `\r\n`) immediately following `'''`; no escapes and no line-ending backslash trimming; allows 1 or 2 `'` directly before closing `'''`.
- **Numbers**:
  - Decimal integers: optional `+`/`-`, no leading zeros (`0`, `+0`, `-0` allowed; `01`, `-00` rejected); underscores `_` must sit between two digits (no leading, trailing, or consecutive `__`).
  - Prefixed integers (`0x`, `0o`, `0b`, lowercase prefix only): signs (`+`/`-`) are rejected; leading zeros after prefix are allowed (`0x00ff`); underscores only between valid base digits.
  - Floats: optional `+`/`-`; integer part forbids leading zeros; decimal point `.` requires at least one digit on both sides (`.5`, `1.`, `1.e2` rejected); exponent (`e`/`E`, optional sign) allows leading zeros (`1e06`); underscores only between digits of the same part (never adjacent to `.` or `e`); special values `inf`, `+inf`, `-inf`, `nan`, `+nan`, `-nan` are strictly lowercase.
- **Four Date-Time Types & Calendar Validation**:
  - Offset Date-Time (`datetime`): `YYYY-MM-DD[T|t| ]HH:MM:SS[.frac](Z|z|[+-]HH:MM)`
  - Local Date-Time (`datetime-local`): `YYYY-MM-DD[T|t| ]HH:MM:SS[.frac]`
  - Local Date (`date-local`): `YYYY-MM-DD`
  - Local Time (`time-local`): `HH:MM:SS[.frac]`
  - Must pass real Gregorian calendar validation (e.g. `2024-02-29` valid, `2023-02-29` and `2024-04-31` rejected), `00<=HH<=23`, `00<=MM<=59`, `00<=SS<=59`, offset `00<=HH<=23` and `00<=MM<=59`, and fractional seconds require at least one digit after `.`.
  - Canonical output normalizes date/time separator to `T`, `z` to `Z`, and strips trailing zeros from fractional seconds (dropping `.` if all zeros).
- **Arrays**: Multiline allowed, heterogeneous elements allowed, trailing comma and inline `#` comments allowed; empty elements (`[1,,2]`, `[,1]`) rejected.

## Typed JSON Output Contract

Tables map to JSON objects, arrays map to JSON arrays, and scalar leaves encode as `{"type": "<kind>", "value": "<canonical_str>"}`:
- `string`: decoded string value
- `integer`: canonical base-10 string (`"42"`, `"-7"`, `"0"`)
- `float`: `"inf"`, `"-inf"`, `"nan"` (for any NaN), or Python `str(float_val)` for finite floats (`"0.0"`, `"-0.0"`, `"3.14"`)
- `bool`: `"true"` or `"false"`
- `datetime`, `datetime-local`, `date-local`, `time-local`: canonical ISO-8601 string

```json
[{
  "name": "basic_toml",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse",
      "ok": true,
      "data": {
        "title": {"type": "string", "value": "gateway"},
        "server": {"port": {"type": "integer", "value": "8080"}}
      }
    }
  ]
}]
```
