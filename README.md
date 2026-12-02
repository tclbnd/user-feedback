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

## Tests

```bash
npm test          # node --test tests/
```

## Contract

`auditMsgPack(buffer)` decodes all MessagePack format families (`nil`, `bool`, `fixint`/`uint`/`int` 8..64 using `BigInt` without precision loss, `float32`/`64`, `str` 8..32 with strict UTF-8, `bin` 8..32, `array`/`map` 16..32, `fixext` 1/2/4/8/16, `ext` 8/16/32) and Official Timestamp Extension Type `-1` (`timestamp 32`, `64`, and `96`, rejecting `nanoseconds >= 1e9` or invalid byte lengths). Rejects reserved `0xC1`, truncated inputs, trailing bytes, invalid UTF-8 (overlong sequences, surrogates, codepoints above `U+10FFFF`, stray continuation bytes), and duplicate map keys (compared by minimal canonical key bytes, so differing non-minimal wire encodings of the same key still collide) with `MsgPackError`.

Valid report:

```json
{
  "file": "fixtures/basic_rpc.mpk",
  "valid": true,
  "error": null,
  "input_bytes": 29,
  "minimal_bytes": 29,
  "is_minimal": true,
  "minimal_sha256": "...",
  "root_type": "map",
  "stats": { "items": 11, "ints": 3, "floats": 0, "strings": 4, "bins": 0, "exts": 0, "timestamps": 0 },
  "value": { "$map": [["id", 7], ["method", "ping"], ["params", [1, -2, true, null]]] }
}
```

- `value`: integers inside the JS safe-integer range are returned as numbers, otherwise `{"$int": "<decimal>"}` (this preserves every 64-bit value, e.g. `uint64` max and `int64` min, without `>53`-bit distortion); finite floats as numbers (`-0` -> `0`), non-finite as `{"$float": "NaN"|"Infinity"|"-Infinity"}`; binary as `{"$bin": "<hex>"}`; generic ext as `{"$ext": <i8>, "hex": "<hex>"}`; timestamp as `{"$timestamp": {"seconds": <num|$int>, "nanoseconds": <int>, "bits": 32|64|96}}` where `bits` records the original on-wire container; maps as `{"$map": [[k, v], ...]}` preserving entry order.
- Minimal re-encoding picks the shortest int/str/bin/array/map/ext wire family while preserving map entry order. Floats keep their original width (a `float32` stays `float32` instead of being widened); timestamps are re-packed into the shortest container that can represent the value (`timestamp 32` when `ns == 0` and seconds fit 32 unsigned bits, else `timestamp 64` when seconds fit 34 bits, else `timestamp 96`), so a non-minimal original container is reflected in `is_minimal: false` while `bits` still reports the original width. `minimal_sha256` is the lowercase hex SHA-256 of the minimal bytes, and minimal re-encoding is a fixed point (re-auditing those bytes yields the same bytes).
- `encodeMinimal(value)` accepts the same JSON-safe representation (plus `BigInt`, `Buffer`/`Uint8Array`, and plain JS arrays/values) and returns the minimal `Buffer`; safe-integer numbers encode as the shortest int, other finite/non-finite numbers as `float64`.
- Invalid report: `{ "file": "...", "valid": false, "error": "<message>" }`.
