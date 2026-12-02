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

## Tests

```bash
python3 -B -m unittest discover -s tests -t .
```

## Decoding Contract

- gRPC frames: 1-byte compressed flag (`0` or `1`) + 4-byte big-endian unsigned length + payload. The length is read with `struct.unpack(">I")`, so frames above 255 bytes are addressed correctly. Any other flag value, a header shorter than 5 bytes, or a length that runs past the end of the buffer is rejected (no silent truncation). `grpc-encoding` must be `identity` (default) or `gzip`; compressed frames require `gzip`, are decompressed independently per frame, and enforce `max_message_bytes` on the *decompressed* size. Uncompressed frames enforce the same limit on the wire payload. Corrupt, truncated, or trailing-garbage gzip streams are rejected; concatenated gzip members are joined as the gzip spec allows.
- Proto3 wire types: `0` (varint, at most 10 bytes and 64 bits; `int32`/`int64`/`uint32`/`uint64`/`sint32`/`sint64`/`bool`), `1` (64-bit `fixed64`/`sfixed64`/`double`), `2` (length-delimited `string`/`bytes`/`message`, packed repeated, or repeated entries), `5` (32-bit `fixed32`/`sfixed32`/`float`). Deprecated group wire types `3`/`4`, unknown types `6`/`7`, field numbers outside `1..2^29-1`, reserved field numbers `19000..19999`, truncations, invalid UTF-8 in `string`, and wire-type/schema mismatches are rejected.
- Signed varints (`int32`/`int64`) are sign-extended two's complement; `uint32`/`uint64` are masked to their width; `sint32`/`sint64` apply ZigZag decoding. `bool` is `false` only for `0`. Scalar repeats use last-one-wins.
- Repeated scalar fields merge unpacked and packed occurrences in wire order; packed payloads are validated (whole fixed-width values, no truncated varints). Repeated messages and strings append rather than overwrite.
- A singular nested message that appears more than once is merged field-by-field per the proto merge rules (nested messages recurse, repeated sub-fields concatenate, scalars take the last value).
- `grpc-status-details-bin`: accepts padded or unpadded Base64 in either the standard or URL-safe alphabet; decodes `google.rpc.Status` (`code`, `message`, `details`) and verifies `code` equals a non-zero `grpc-status` when `grpc-status` is present. Unpacks `google.rpc.BadRequest`, `google.rpc.RetryInfo`, and `google.rpc.ErrorInfo`; unknown `Any` types emit `{"@type": url, "raw_b64": ...}`. An `Any` without `type_url` is rejected.
- An empty body decodes to zero frames.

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
