# wsframe

Zero-dependency Python 3.9 RFC 6455 server-side WebSocket streaming frame decoder, fragmentation state machine, incremental UTF-8 validator, and Close frame checker.

## Layout

- `wsframe/__init__.py`, `wsframe/wire.py`, `wsframe/stream.py`: Exports `WebSocketProtocolError`, `SchemaError`, `OPCODE_NAMES`, `is_valid_close_code`, `validate_close_payload`, `decode_single_frame`, `WebSocketFrameDecoder`, `decode_stream`, `decode_chunks`, `evaluate_operation`, `evaluate_case`.
- `ws_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_frames.json`, `strict_rfc6455.json`); `tests/test_wsframe.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B ws_check.py fixtures/basic_frames.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases pass schema validation, `1` if any fails schema validation or file read, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `decode`: `{"op": "decode", "raw_hex"?: str, "raw_b64"?: str, "extensions"?: list[str], "max_frame_payload"?: int, "max_message_size"?: int, "require_eof_complete"?: bool}` (provide exactly one of `raw_hex` or `raw_b64`).
  - `decode_chunks`: `{"op": "decode_chunks", "chunks_hex"?: list[str], "chunks_b64"?: list[str], "extensions"?: list[str], "max_frame_payload"?: int, "max_message_size"?: int, "require_eof_complete"?: bool}` (provide exactly one non-empty list of hex or base64 chunks).

Defaults: `extensions=[]`, `max_frame_payload=65536`, `max_message_size=1048576`, `require_eof_complete=true`. Only `"permessage_deflate"` is a recognized extension name (unknown or duplicate entries fail schema validation). Invalid schemas (non-dict case, empty/missing `operations`, unknown `op`, missing/dual payload fields, invalid hex/base64, non-bool `require_eof_complete`, bool or `< 1` size limits) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 6455 Server-Side Frame & State Machine Rules

- **Client masking (§5.1, §5.3)**: Every frame sent from client to server MUST set `MASK=1` (even for 0-byte payload, which still carries a 4-byte masking key). Any frame with `MASK=0` fails immediately with `UNMASKED_CLIENT_FRAME` (`close_code=1002`).
- **Opcodes (§5.2)**: Valid opcodes are `0x0` (`continuation`), `0x1` (`text`), `0x2` (`binary`), `0x8` (`close`), `0x9` (`ping`), `0xA` (`pong`). Reserved opcodes (`0x3..0x7`, `0xB..0xF`) fail with `UNKNOWN_OPCODE` (`1002`).
- **Minimal payload length encoding & 64-bit MSB (§5.2)**:
  - `len7 == 126`: 16-bit big-endian length MUST be `>= 126`, else `NON_MINIMAL_LENGTH` (`1002`).
  - `len7 == 127`: 64-bit big-endian length MUST have its most significant bit `0` (`INVALID_EXTENDED_LENGTH`, `1002`) and value `>= 65536` (`NON_MINIMAL_LENGTH`, `1002`).
  - Payload length exceeding `max_frame_payload` fails with `MESSAGE_TOO_BIG` (`1009`).
- **RSV1/RSV2/RSV3 & `permessage_deflate` (§5.2, RFC 7692)**: `RSV2` and `RSV3` must always be `0` (`RESERVED_RSV_BITS`, `1002`). Without `"permessage_deflate"`, `RSV1` must also be `0`. When `"permessage_deflate"` is enabled, `RSV1=1` is permitted ONLY on the first frame of a data message (`opcode` `0x1` or `0x2`), marking `compressed: true` (compressed text messages skip UTF-8 decoding and set `text: null`); `RSV1=1` on continuation (`0x0`) or control frames (`0x8`/`0x9`/`0xA`) fails with `RESERVED_RSV_BITS` (`1002`).
- **Control frames (§5.5)**: Opcodes `0x8`, `0x9`, `0xA` MUST have `FIN=1` (`FRAGMENTED_CONTROL_FRAME`, `1002`) and payload length `<= 125` (`CONTROL_FRAME_TOO_LARGE`, `1002`). Control frames MAY be interleaved inside an ongoing fragmented data message and emit their events (`ping`, `pong`, `close`) immediately upon arrival without disrupting active fragment state.
- **Data fragmentation state machine (§5.4)**:
  - Receiving `0x0` (`continuation`) with no active fragmented message fails with `UNEXPECTED_CONTINUATION` (`1002`).
  - Receiving a new data frame (`0x1` or `0x2`) while a fragmented message is unfinished fails with `INTERLEAVED_DATA_FRAME` (`1002`).
  - Assembled message size exceeding `max_message_size` fails with `MESSAGE_TOO_BIG` (`1009`).
- **Incremental strict UTF-8 validation (§5.6, §8.1)**: Uncompressed text messages (`opcode=1`, `compressed=false`) validate UTF-8 incrementally across fragments (allowing multi-byte UTF-8 characters to be split across fragment boundaries). Illegal byte sequences (including overlong encodings, UTF-16 surrogates, out-of-range code points) fail immediately when the offending fragment arrives with `INVALID_UTF8` (`1007`), and trailing incomplete multi-byte sequences fail on the final `FIN=1` fragment with `INVALID_UTF8` (`1007`). Binary messages (`opcode=2`) allow arbitrary bytes (`text: null`).
- **Close frame validation (§5.5.1, §7.4)**: Payload length `0` is valid (`code: null`, `reason: ""`); length `1` fails with `INVALID_CLOSE_PAYLOAD` (`1002`); length `>= 2` decodes the big-endian 16-bit status code and strictly validates the remaining reason bytes as UTF-8 (`INVALID_UTF8`, `1007`). Valid wire status codes are `1000..1003`, `1007..1014`, and `3000..4999`; any other code (`< 1000`, `1004`, `1005`, `1006`, `1015`, `1016..2999`, `>= 5000`) fails with `INVALID_CLOSE_CODE` (`1002`).
- **Streaming EOF & fail-fast error contract**: When `require_eof_complete` is true, trailing partial frame bytes at EOF fail with `TRUNCATED_FRAME` (`1002`), and an unfinished fragmented data message fails with `INCOMPLETE_MESSAGE` (`1002`). On any protocol/UTF-8/size error, decoding halts immediately without processing later frames and returns `ok: false`, `close_code`, `error_code`, `error`, plus only the `frames` and `events` emitted strictly prior to the failing frame (or EOF check).

## Output Contract

```json
[{
  "name": "basic_frames",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "decode",
      "ok": true,
      "close_code": null,
      "error_code": null,
      "error": null,
      "frames": [
        {"fin": true, "rsv1": false, "rsv2": false, "rsv3": false, "opcode": 1, "opcode_name": "text", "masked": true, "payload_len": 5, "payload_hex": "48656c6c6f"}
      ],
      "events": [
        {"type": "message", "opcode": 1, "compressed": false, "text": "Hello", "payload_hex": "48656c6c6f", "size": 5}
      ]
    }
  ]
}]
```
