# pemcodec

Zero-dependency Python 3.9 RFC 4648 strict multi-base codec (`base16`, `base32`, `base32hex`, `base64`, `base64url`) with non-canonical trailing bit enforcement and RFC 7468 PEM encapsulation parser/re-encoder.

## Layout

- `pemcodec/__init__.py`, `pemcodec/rfc4648.py`, `pemcodec/pem.py`: Exports `PemCodecError`, `encode_bytes`, `decode_bytes`, `parse_pem`, `reencode_pem`, `evaluate_case`.
- `pem_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_codec.json`, `strict_rfc4648_7468.json`); `tests/test_pemcodec.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B pem_check.py fixtures/basic_codec.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any case fails schema/read validation, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `encode`: `{"op": "encode", "encoding": str, "data_hex": str, "padding"?: bool, "lowercase"?: bool}`. `encoding` must be one of `"base16"`, `"base32"`, `"base32hex"`, `"base64"`, `"base64url"`. `data_hex` is an even-length ASCII hex string (empty string allowed). Defaults: `padding=true`, `lowercase=false` (`lowercase` applies only to `base16`).
  - `decode`: `{"op": "decode", "encoding": str, "text": str, "padding_mode"?: str, "case_insensitive"?: bool, "strict_canonical"?: bool}`. Defaults: `padding_mode="required"`, `case_insensitive=false`, `strict_canonical=true`. `padding_mode` must be `"required"`, `"forbidden"`, or `"optional"`.
  - `parse_pem`: `{"op": "parse_pem", "text": str, "strict_canonical"?: bool, "max_line_length"?: int}`. Defaults: `strict_canonical=true`, `max_line_length=64` (integer `>= 4`, non-bool).
  - `reencode_pem`: `{"op": "reencode_pem", "text": str, "strict_canonical"?: bool, "max_line_length"?: int, "line_width"?: int, "eol"?: str}`. Defaults: `strict_canonical=true`, `max_line_length=64`, `line_width=64` (integer `>= 4` and multiple of `4`, non-bool), `eol="\n"` (must be `"\n"` or `"\r\n"`).

Invalid case schemas (unknown `op`, unknown `encoding`, invalid `data_hex`, unknown `padding_mode`, non-bool flags, bool or invalid `max_line_length`/`line_width`, invalid `eol`, non-str `text`) produce `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 4648 & RFC 7468 Rules Summary

- **Alphabets**:
  - `base16`: `0-9A-F` (RFC 4648 §8). `case_insensitive=true` additionally accepts `a-f`. No padding (`=` is `INVALID_CHAR`). Check characters first (`INVALID_CHAR`), then even length (odd length -> `ODD_LENGTH`).
  - `base32`: `A-Z2-7` (RFC 4648 §6 Table 3); `base32hex`: `0-9A-V` (RFC 4648 §7 Table 4). Both support `case_insensitive=true` (folding ASCII `a-z` to `A-Z`).
  - `base64`: `A-Za-z0-9+/` (RFC 4648 §4 Table 1); `base64url`: `A-Za-z0-9-_` (RFC 4648 §5 Table 2). Both are always case-sensitive even if `case_insensitive=true`, and strictly reject cross-alphabet characters (`+`/`/` in `base64url`, `-`/`_` in `base64`) as well as whitespace with `INVALID_CHAR`.
- **Padding modes (Base32 / Base32hex / Base64 / Base64url)**:
  - `=` may appear only as a contiguous suffix; any data character after `=` fails with `INVALID_PADDING`.
  - Valid unpadded body remainder lengths: Base64/Base64url `len % 4 in {0, 2, 3}` (required `=` counts: `0, 2, 1`; remainder `1` -> `INVALID_PADDING`); Base32/Base32hex `len % 8 in {0, 2, 4, 5, 7}` (required `=` counts: `0, 6, 4, 3, 1`; remainders `1, 3, 6` -> `INVALID_PADDING`).
  - `padding_mode="required"`: exact RFC 4648 `=` count required (`0` when remainder is `0`).
  - `padding_mode="forbidden"`: zero `=` characters allowed.
  - `padding_mode="optional"`: either `0` or the exact required `=` count is allowed; partial or excess padding (e.g. `TQ=`, `MY===`, `AAAA=`) fails with `INVALID_PADDING`.
- **Canonical trailing bits (RFC 4648 §3.5)**:
  - When `strict_canonical=true` (default), all unused low bits in a partial final block must be `0`, otherwise fail with `NON_CANONICAL_BITS`:
    - Base64/Base64url: 2-char tail checks low 4 bits (`AB==` rejected, `AA==`/`AQ==` accepted); 3-char tail checks low 2 bits (`AAB=` rejected, `AAA=` accepted).
    - Base32/Base32hex: 2-char tail checks low 2 bits (`AB======` rejected), 4-char tail checks low 4 bits, 5-char tail checks low 1 bit, 7-char tail checks low 3 bits.
  - When `strict_canonical=false`, unused trailing bits are discarded on decode.
- **RFC 7468 PEM parsing (`parse_pem`)**:
  - Lines are split strictly on `\r\n` or `\n` (never on `\x0b`, `\x0c`, `\u2028`, or bare `\r`). Any bare `\r` inside a block or on a boundary line fails with `PEM_INVALID_NEWLINE`.
  - Explanatory text outside PEM blocks (preamble, inter-block notes, epilogue) is skipped; zero blocks yields `ok: true, blocks: [], block_count: 0`.
  - Boundary lines are `-----BEGIN <LABEL>-----` and `-----END <LABEL>-----` with no leading/trailing whitespace. `<LABEL>` must satisfy RFC 7468 §3: non-empty printable ASCII (`0x21-0x2C`, `0x2E-0x7E`) separated internally by at most a single space or single `-` (`^[\x21-\x2c\x2e-\x7e]+(?:[ -][\x21-\x2c\x2e-\x7e]+)*$`). Malformed labels or whitespace-padded boundaries fail with `PEM_INVALID_LABEL`.
  - Encountering `-----END ...-----` outside a block fails with `PEM_UNEXPECTED_END`. A nested `-----BEGIN ...-----` inside an open block or EOF before closing fails with `PEM_UNCLOSED_BLOCK`. Mismatched END label fails with `PEM_LABEL_MISMATCH`.
  - Inside a block: empty lines, whitespace, or non-Base64 characters (`[A-Za-z0-9+/=]`) fail with `PEM_INVALID_BODY`; any line longer than `max_line_length` fails with `PEM_LINE_TOO_LONG`. Empty 0-line body is allowed (`data_hex: "", byte_length: 0, line_count: 0`). Concatenated body lines are decoded with strict Base64 (`padding_mode="required"`, `strict_canonical`), mapping decode errors to `PEM_INVALID_BODY`, `PEM_INVALID_PADDING`, and `PEM_NON_CANONICAL_BITS`.
  - Multiple PEM blocks are extracted in appearance order.
- **PEM re-encoding (`reencode_pem`)**:
  - Runs strict `parse_pem` first; on success strips all non-block text, encodes each block as canonical padded Base64 wrapped to `line_width` characters per line (default `64`), emits `-----BEGIN <LABEL>-----` / wrapped lines / `-----END <LABEL>-----` with every line terminated by `eol`, and concatenates all blocks in order.

## Output Contract

```json
[{
  "name": "basic_codec",
  "valid": true,
  "error": null,
  "results": [
    {"op": "encode", "ok": true, "encoding": "base64", "encoded": "Zm9v", "byte_length": 3},
    {"op": "decode", "ok": true, "encoding": "base64", "data_hex": "666f6f", "byte_length": 3, "error_code": null},
    {
      "op": "parse_pem", "ok": true, "block_count": 1, "error_code": null,
      "blocks": [{"label": "CERTIFICATE", "data_hex": "666f6f", "byte_length": 3, "line_count": 1}]
    },
    {
      "op": "reencode_pem", "ok": true, "block_count": 1, "error_code": null,
      "pem": "-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n"
    }
  ]
}]
```

Failed decode/PEM operations keep `valid: true` at case level and return `ok: false` with deterministic `error_code`.
Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
