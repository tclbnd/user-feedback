# h1guard

Zero-dependency Python 3.9 RFC 9112 HTTP/1.1 request parser, chunked transfer decoder, trailer merger, and CL/TE request smuggling guard.

## Layout

- `h1guard/__init__.py`, `h1guard/parser.py`, `h1guard/chunked.py`: Exports `HTTPGuardError`, `FORBIDDEN_TRAILERS`, `parse_http1_request`, `parse_http1_pipeline`, `decode_chunked_body`, `evaluate_case`.
- `h1_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_h1guard.json`, `strict_h1guard.json`); `tests/test_h1guard.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B h1_check.py fixtures/basic_h1guard.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have `valid: true`, `1` if any fails schema/read validation, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `inspect`: `{"op": "inspect", "raw"?: str, "raw_b64"?: str, "max_body_bytes"?: int}` (provide exactly one of `raw` or `raw_b64`; `max_body_bytes` defaults to `65536`, non-negative non-bool `int`).
  - `pipeline`: `{"op": "pipeline", "raw"?: str, "raw_b64"?: str, "max_body_bytes"?: int}`. Parses back-to-back HTTP/1.1 requests from one byte stream until exhausted or until the first rejected request is encountered (included in `requests`, setting `pipeline.ok: false`). Empty stream returns a single `400` rejection.

Invalid outer schemas return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`. HTTP-level rejections inside valid operations return `ok: false` with the appropriate HTTP `status` (`400`, `413`, or `505`) and non-empty `error`.

## RFC 9112 Guard Rules

- **Strict CRLF Line Endings (§2.2)**: Request line, every header line, header terminator empty line, chunk-size lines, chunk-data terminators, trailer lines, and final trailer empty line MUST end with strict `\r\n`. Any bare `\n` or bare `\r` in framing lines is rejected with `400` (payload bytes inside a `Content-Length` body or chunk data may contain any bytes).
- **Request Line (§3)**: Strictly `method SP request-target SP HTTP-version` separated by exactly two single `SP` (`0x20`) bytes (no leading/trailing space, double space, or `HTAB`). `method` is a non-empty HTTP token (`tchar`); `request-target` is non-empty visible ASCII (`0x21..0x7E`); `HTTP-version` must match `HTTP/\d\.\d` (`400` otherwise) and must be `HTTP/1.1` (other valid `HTTP/x.y` such as `HTTP/1.0` or `HTTP/2.0` returns `505`).
- **Headers (§5)**:
  - `obs-fold` continuation lines starting with `SP` or `HTAB` are strictly rejected (`400`).
  - Any whitespace before `:` (e.g. `Host : example.com`) or non-`tchar` characters in a field name is rejected (`400`).
  - Header values strip leading/trailing OWS (`SP`/`HTAB`) and forbid control characters (`0x00..0x08`, `0x0A..0x1F`, `0x7F`). Header names are normalized to lowercase while preserving multi-value lists.
- **Unique Valid `Host` (§3.2)**: HTTP/1.1 requires **exactly one** `Host` header (`400` if missing or duplicated across any casing). The value must be a non-empty valid `host[:port]` (hostname/IPv4 or bracketed IPv6 `[::1]`, optional numeric port `0..65535`, no whitespace or `@`/`/`).
- **CL / TE Request Smuggling Prevention (§6.1, §6.3)**:
  - **Simultaneous `Transfer-Encoding` and `Content-Length` is always rejected (`400`)** regardless of order, casing, or values.
  - **Multiple `Content-Length` values** (multiple headers or comma-separated lists): every item after stripping OWS must match `^[0-9]+$` (rejecting `+5`, `-1`, empty items, or non-digits -> `400`), and **all parsed integer values must be identical** (conflicting values -> `400`). Body exceeding `max_body_bytes` returns `413`; fewer available bytes than declared returns `400`.
  - **`Transfer-Encoding` chain**: split across headers and commas (rejecting empty items -> `400`), lowercase each coding, allow only `{"chunked", "gzip", "deflate", "compress"}` (`400` on unknown codings), and require **`chunked` to appear exactly once and as the final coding** (rejecting `chunked, gzip`, `chunked, chunked`, or `gzip` without `chunked` -> `400`).
- **Chunked Transfer Decoding (§7.1)**:
  - Each chunk header line is `chunk-size [BWS ; chunk-ext] CRLF`. `chunk-size` must match `^[0-9A-Fa-f]+$` with **no leading whitespace, sign (`+`/`-`), or `0x` prefix** (and no trailing whitespace when `;` is absent).
  - Optional `;chunk-ext` entries (`; name [= (token | quoted-string)]` with optional BWS around `;` and `=`) are syntax-validated and ignored; malformed extensions return `400`.
  - Each non-zero chunk consumes exactly `chunk_size` body bytes followed immediately by `\r\n` (enforcing `max_body_bytes` -> `413`; missing data or wrong terminator -> `400`).
  - A `0`-sized chunk (e.g. `0`, `000`, `0;ext=1`) terminates body chunks and transitions to trailer headers until an empty `\r\n` line.
- **Trailers & Forbidden List (§7.1.2, RFC 9110 §6.5.1)**:
  - Trailer lines follow the exact same strict header rules (CRLF, no obs-fold, no whitespace before `:`).
  - Any trailer whose lowercase name is in `FORBIDDEN_TRAILERS` (`host`, `content-length`, `transfer-encoding`, `authorization`, `te`, `trailer`, `cache-control`, `expect`) is rejected with `400`.
  - Allowed trailers are recorded in `trailers` and appended to `merged_headers` without overwriting existing headers.

## Output Contract

- `inspect` (accepted):
  `{"op": "inspect", "ok": true, "status": 200, "method": "...", "target": "...", "version": "HTTP/1.1", "host": "...", "framing": "none|content_length|chunked", "transfer_encodings": [...], "content_length": int|null, "headers": {...}, "trailers": {...}, "merged_headers": {...}, "body_b64": "...", "body_text": str|null, "body_length": int, "chunks": [...], "consumed_bytes": int, "trailing_bytes": int, "error": null}`
- `inspect` (rejected):
  `{"op": "inspect", "ok": false, "status": 400|413|505, "error": "<message>"}`
- `pipeline`:
  `{"op": "pipeline", "ok": bool, "requests": [<request_result_without_op>, ...]}`
