# resp3router

Zero-dependency Python 3.9 Redis RESP2/RESP3 stream parser and multi-frame router following the Redis RESP3 Serialization Protocol Specification and Redis inline command splitting rules.

## Layout

- `resp3router/__init__.py`, `resp3router/parser.py`: Exports `parse_stream`, `evaluate_case`, `RespError`.
- `resp3_eval.py`: CLI; `fixtures/`: JSON cases; `tests/test_resp3.py`: `unittest` suite.

## Supported protocol surface

Prefixes: `+` simple string, `-` simple error, `:` integer, `$` bulk string (incl. `$-1` null and
`$?` streamed chunks), `*` array (incl. `*-1` null and `*?` streamed), `_` null, `,` double
(`inf` / `-inf` / `nan`, `-0.0` normalized to `0.0`), `#` boolean, `(` big number, `=` verbatim
string, `!` blob error, `%` map (incl. `%?` streamed), `~` set (incl. `~?` streamed), `>` push,
`|` attribute (merged into the next reply, multiple attribute frames allowed).

Boundary validation: strict CRLF, base-10 integer/count syntax, signed 64-bit integer range,
`-1` only accepted where RESP2 uses it (bulk/array) and rejected for set/map/attribute/push,
streamed chunk lines must be `;len`, streamed aggregates must end with `.`, map keys must have a
value, push must start with a text string, element counts must fit inside the remaining input,
extreme nesting reports a protocol error instead of leaking `RecursionError`. Binary bulk payloads
are emitted as `value_b64`.

Inline commands follow Redis `sdssplitargs`: whitespace/blank lines ignored, single/double quotes,
`\xHH`, `\n`,`\r`,`\t`,`\b`,`\a`, and `\'` inside single quotes; unbalanced quotes are errors. The
command verb is upper-cased.

## Input JSON & CLI

```bash
python3 -B resp3_eval.py fixtures/basic_resp2.json [more_cases.json ...]
```

Each JSON file is an object with optional `name` (defaults to stem) and `raw` (UTF-8 wire text) or `raw_b64` (Base64 wire bytes). Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Output Contract

```json
[{
  "name": "basic_resp2", "valid": true, "error": null, "frame_count": 2,
  "frames": [{"type": "simple_string", "value": "OK"}, {"type": "integer", "value": 42}],
  "replies": [{"type": "simple_string", "value": "OK"}, {"type": "integer", "value": 42}],
  "pushes": [], "inline_commands": []
}]
```

Node shapes:
- `simple_string`: `{"type": "simple_string", "value": "<str>"}`; `integer`: `{"type": "integer", "value": <int64>}`.
- `simple_error` / `blob_error`: `{"type": "...", "code": "<word>", "message": "<rest>", "raw": "<text>"}`.
- `bulk_string`: `{"type": "bulk_string", "value": "<utf8>"}` (or `"value_b64"` if non-UTF-8; `"streamed": true` when chunked).
- `verbatim_string`: `{"type": "verbatim_string", "format": "<3-byte>", "value": "<text>"}`.
- `null`: `{"type": "null"}`; `boolean`: `{"type": "boolean", "value": true|false}`.
- `double`: `{"type": "double", "value": <float|"inf"|"-inf"|"nan">}` (`-0.0`->`0.0`); `big_number`: `{"type": "big_number", "value": "<int_str>"}`.
- `array` / `set`: `{"type": "...", "items": [...]}`; `map`: `{"type": "map", "entries": [[k, v], ...]}` (adds `"streamed": true` if streamed).
- `push`: `{"type": "push", "kind": "<first_str>", "items": [...]}` (top-level -> `pushes`).
- `inline_command`: `{"type": "inline_command", "command": "<UPPER>", "args": [...]}` (top-level -> `inline_commands`).
- Attributes attach as `"attributes": [[k, v], ...]` onto the next target node (never standalone).
- Invalid case: `valid: false`, non-empty `error`, `frame_count: 0`, empty lists.
