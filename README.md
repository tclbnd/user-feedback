# msgpackrpc

Zero-dependency Node.js (ESM) MessagePack full-format parser, strict compliance validator, and minimal canonical re-encoder (`msgpack/msgpack` `spec.md`, including Official Timestamp Extension Type `-1`).

## Layout

- `src/msgpack.mjs`: Exports `auditMsgPack(buffer)`, `encodeMinimal(node)`, and `MsgPackError`.
- `bin/mpack-audit.mjs`: CLI auditing binary `.mpk` payloads.
- `fixtures/`: Binary `.mpk` samples; `tests/test_msgpack.mjs`: `node:test` suite.

## CLI

```bash
node bin/mpack-audit.mjs <payload.mpk> [payload2.mpk ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

## Contract

`auditMsgPack(buffer)` decodes all MessagePack format families (`nil`, `bool`, `fixint`/`uint`/`int` 8..64 using `BigInt` without precision loss, `float32`/`64`, `str` 8..32 with strict UTF-8, `bin` 8..32, `array`/`map` 16..32, `fixext` 1/2/4/8/16, `ext` 8/16/32) and Official Timestamp Extension Type `-1` (`timestamp 32`, `64`, and `96`, rejecting `nanoseconds >= 1e9` or invalid byte lengths). Rejects reserved `0xC1`, truncated inputs, trailing bytes, invalid UTF-8, and duplicate map keys (by minimal canonical key bytes) with `MsgPackError`.

Valid report:

```json
{
  "file": "fixtures/basic_rpc.mpk",
  "valid": true,
  "error": null,
  "input_bytes": 18,
  "minimal_bytes": 18,
  "is_minimal": true,
  "minimal_sha256": "...",
  "root_type": "map",
  "stats": { "items": 5, "ints": 1, "floats": 0, "strings": 3, "bins": 0, "exts": 0, "timestamps": 0 },
  "value": { "$map": [["id", 1], ["method", "ping"]] }
}
```

- `value`: safe integers as JS numbers else `{"$int": "<decimal>"}`; finite floats as numbers (`-0` -> `0`), non-finite as `{"$float": "NaN"|"Infinity"|"-Infinity"}`; binary as `{"$bin": "<hex>"}`; generic ext as `{"$ext": <i8>, "hex": "<hex>"}`; timestamp as `{"$timestamp": {"seconds": <num|decimal>, "nanoseconds": <int>, "bits": 32|64|96}}`; maps as `{"$map": [[k, v], ...]}` preserving entry order.
- Minimal re-encoding picks shortest int/str/bin/array/map/ext/timestamp wire formats while keeping float32/float64 precision and map entry order; `minimal_sha256` is lowercase hex SHA-256 of minimal bytes.
- Invalid report: `{ "file": "...", "valid": false, "error": "<message>" }`.
