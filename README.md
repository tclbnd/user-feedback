# amqpframer

Zero-dependency Node.js (ESM) AMQP 0-9-1 frame stream parser and compliance auditor (AMQP 0-9-1 specification with RabbitMQ field-table errata).

## Layout

- `src/amqp.mjs`: Exports `parseAmqpStream(buffer)` and `AmqpError`.
- `bin/amqp-audit.mjs`: CLI auditing binary `.amqp` captures.
- `fixtures/`: Binary `.amqp` samples; `tests/test_amqp.mjs`: `node:test` suite.

## CLI

```bash
node bin/amqp-audit.mjs <capture.amqp> [capture2.amqp ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

## Contract

`parseAmqpStream(buffer)` validates the AMQP 0-9-1 header, parses method, content header (property bitmap & continuation words), content body, and heartbeat frames, decodes Basic properties and RabbitMQ-compatible field tables/arrays, and reassembles multi-frame bodies per channel. Any header/delimiter/type violation, unsupported type tag, body length mismatch, incomplete message, or truncation throws `AmqpError`.

Valid report:

```json
{
  "file": "fixtures/basic_method.amqp",
  "valid": true,
  "protocol": { "major": 0, "minor": 9, "revision": 1 },
  "frame_count": 4,
  "heartbeat_count": 0,
  "frames": [
    { "index": 0, "type": "METHOD", "channel": 1, "size": 11, "class_id": 60, "method_id": 10, "arg_size": 7, "sha256_prefix": "0123456789abcdef" }
  ],
  "messages": [
    {
      "channel": 1, "class_id": 60, "body_size": 5, "body_frames": 1,
      "property_flags": [32768], "properties": { "content_type": "text/plain" },
      "body_sha256_prefix": "2cf24dba5fb0a30e", "body_utf8": "hello"
    }
  ]
}
```

- `frames`: `METHOD` adds `class_id`, `method_id`, `arg_size`, `sha256_prefix`; `HEADER` adds `class_id`, `body_size`, `property_flags`; `BODY` adds `sha256_prefix`; `HEARTBEAT` has base fields only.
- `messages`: ordered by Content Header appearance; `properties` uses lowercase snake_case Basic names for set flags only.
- Property flags are read as 16-bit words following the LSB continuation bit; all 14 Basic properties (content-type through cluster-id) are decoded, including the `headers` field table.
- Field-table value tags: `t` boolean, `b`/`B` signed/unsigned octet, `s`/`U` signed short (the RabbitMQ `s`-is-signed errata), `u` unsigned short, `I`/`i` signed/unsigned 32-bit, `L`/`l` signed/unsigned 64-bit, `f`/`d` floats, `D` decimal, `S` long string, `A` array, `T` timestamp, `F` nested table, `V` void, `x` byte array. Nested tables/arrays recurse; unknown tags throw `AmqpError`.
- Field-table values: 64-bit ints/timestamps use JS numbers when safe else decimal strings; decimals format as exact fixed-point strings with `scale` digits (e.g. `"-123.45"`); voids -> `null`; floats normalize `-0` -> `0`; byte arrays (`x`) surface as lowercase hex strings.
- Frame state machine: validates the 0xCE frame-end marker on every frame, heartbeat frames only on channel 0 with an empty payload, zero content weight, and reassembles multi-frame BODY content per channel against the declared `body_size` (rejecting overflow, orphan BODY frames, overlapping headers, and incomplete messages).
- `sha256_prefix` / `body_sha256_prefix`: first 16 lowercase hex chars of SHA-256 (the body hash covers the fully reassembled content, not individual fragments); `body_utf8`: UTF-8 string (empty string for zero-length bodies), never `null`.
- Invalid report: `{ "file": "...", "valid": false, "error": "<message>" }`.
