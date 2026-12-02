# grpccodec

Zero-dependency Python 3.9 gRPC over HTTP/2 Length-Prefixed frame decoder, Protobuf v3 wire parser, and `grpc-status-details-bin` (`google.rpc.Status` + `Any`) inspector.

## Layout

- `grpccodec/__init__.py`, `grpccodec/codec.py`: Exports `decode_frames`, `decode_message`, `decode_status_details`, `inspect_case`, `GrpcCodecError`.
- `grpc_inspect.py`: CLI; `fixtures/`: JSON cases; `tests/test_grpccodec.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B grpc_inspect.py fixtures/basic_unary.json [more_cases.json ...]
```

Each JSON object accepts optional `name` (default: stem), optional `headers` (e.g. `{"grpc-encoding": "gzip"}`), optional `trailers` (e.g. `{"grpc-status": "3", "grpc-status-details-bin": "..."}`), optional `body_b64` / `body_hex` (concatenated gRPC DATA bytes), optional `schema` (field-number string -> `{"name", "type", "repeated"?, "fields"?}`), and optional `max_message_bytes` (default `1048576`).
Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Decoding Contract

- gRPC frames: 1-byte compressed flag (`0` or `1`) + 4-byte big-endian length + payload. Compressed frames require `grpc-encoding: gzip`, decompress independently per frame, and enforce `max_message_bytes`.
- Proto3 wire types: `0` (varint <=10 bytes; `int32`/`int64`/`uint32`/`uint64`/`sint32`/`sint64`/`bool`), `1` (64-bit `fixed64`/`sfixed64`/`double`), `2` (length-delimited `string`/`bytes`/`message` merged across repeats, packed repeated merged with unpacked in order), `5` (32-bit `fixed32`/`sfixed32`/`float`). Deprecated group types `3`/`4`, unknown types `6`/`7`, reserved field numbers `19000..19999`, and truncations are rejected. Scalar repeats use last-one-wins.
- `grpc-status-details-bin`: accepts padded or unpadded Base64; decodes `google.rpc.Status` (`code`, `message`, `details`) and verifies `code` matches non-zero `grpc-status` when `grpc-status` is present. Unpacks `google.rpc.BadRequest`, `google.rpc.RetryInfo`, and `google.rpc.ErrorInfo`; unknown `Any` types emit `{"@type": url, "raw_b64": ...}`.

## Output Contract

```json
[{
  "name": "basic_unary", "valid": true, "error": null,
  "frame_count": 1,
  "frames": [{"compressed": false, "wire_len": 12, "decoded_len": 12, "fields": {"id": 7, "user": "ada"}}],
  "status": null
}]
```

- Invalid case: `valid: false`, non-empty `error`, `frame_count: 0`, `frames: []`, `status: null`.
