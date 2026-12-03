# mpform

Zero-dependency Python 3.9 streaming `multipart/form-data` parser (RFC 7578 / RFC 2046) and `Content-Disposition` parameter decoder (RFC 8187).

## Layout

- `mpform/__init__.py`, `mpform/headers.py`, `mpform/parser.py`: Exports `MultipartError`, `extract_boundary`, `parse_part_headers`, `parse_content_disposition`, `decode_ext_value`, `validate_filename`, `MultipartStreamParser`, `parse_multipart`, `evaluate_operation`, `evaluate_case`.
- `mpform_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_upload.json`, `strict_rfc7578.json`); `tests/test_mpform.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B mpform_check.py fixtures/basic_upload.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any case fails schema validation or file read, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `parse`: `{"op": "parse", "content_type": str, "body_b64"?: str, "body_text"?: str, "filename_policy"?: "reject"|"sanitize", "max_parts"?: int}` (provide exactly one of `body_b64` or `body_text`; default `filename_policy`: `"reject"`, default `max_parts`: `64`).
  - `parse_chunks`: `{"op": "parse_chunks", "content_type": str, "chunks_b64": list[str], "filename_policy"?: "reject"|"sanitize", "max_parts"?: int}` (non-empty list of base64 byte chunks fed incrementally to `MultipartStreamParser`; output must match single-buffer `parse`).

Invalid schemas (non-dict case, empty/missing `operations`, unknown `op`, non-string `content_type`, missing or dual `body_b64`/`body_text`, invalid base64, empty/non-list `chunks_b64`, invalid `filename_policy`, `max_parts < 1` or bool) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 7578 / RFC 2046 / RFC 8187 Rules Summary

- **`Content-Type` & `boundary` (RFC 2046 §5.1.1, RFC 7578 §4.1)**: Media type must be `multipart/form-data` (case-insensitive), else `INVALID_CONTENT_TYPE`. Parameter names are case-insensitive; quoted parameter values respect escapes. Missing or duplicate `boundary` yields `INVALID_BOUNDARY`. After unquoting, `boundary` length must be `1..70`, every character must belong to RFC 2046 `bchars` (`A-Za-z0-9'()+_,-./:=? `), and the final character cannot be a space (`INVALID_BOUNDARY`).
- **Framing, preamble/epilogue, and CRLF ownership (RFC 2046 §5.1.1)**: Supports CRLF (`\r\n`) and LF (`\n`) line endings. Only top-level `--<boundary>` (followed by optional SP/HTAB and line ending) and closing `--<boundary>--` (followed by optional SP/HTAB and line ending or EOF) act as delimiters. Text before the opening delimiter (preamble) and after the closing delimiter (epilogue) is ignored. Inline occurrences of `--<boundary>` not at a line start, or tokens like `--<boundary>extra`, never split a part. The single CRLF (or LF) immediately preceding the next boundary belongs to the delimiter, not to the preceding part body; any extra trailing newline remains in the body. Missing opening delimiter yields `MISSING_OPENING_BOUNDARY`; missing closing `--<boundary>--` yields `MISSING_CLOSING_BOUNDARY`; exceeding `max_parts` yields `TOO_MANY_PARTS`. Streaming `MultipartStreamParser.feed()` / `finish()` must produce identical output regardless of how chunk boundaries split delimiters or headers.
- **Part headers (RFC 7578 §4.2–§4.5)**: Headers and body are separated by the first `\r\n\r\n` or `\n\n` (`MALFORMED_HEADERS` if missing). Header names must be valid tokens and are lowercased; values strip outer SP/HTAB. Duplicate headers (case-insensitive) are preserved in order as `headers[lower_name] = [v1, v2, ...]`; duplicate `Content-Disposition` yields `MALFORMED_HEADERS`. Each part requires `Content-Disposition` with type `form-data` (`INVALID_DISPOSITION` if absent, malformed, wrong disposition type, or duplicate parameter) and a non-empty `name` parameter (`MISSING_FIELD_NAME`).
- **RFC 8187 `filename*` priority**: `Content-Disposition` parameters are case-insensitive and respect quoted strings (allowing `;` inside quotes). `filename*` uses `charset'language'value-chars` with supported charsets `UTF-8` and `ISO-8859-1` (case-insensitive), valid RFC 8187 `attr-char` plus `%XX` hex escapes, and strict byte decoding (`INVALID_FILENAME_STAR` on syntax, unsupported charset, bad percent escape, or invalid UTF-8). Whenever both `filename*` and `filename` appear (in any order), `filename*` takes precedence (`filename_source`: `"filename*"`, `"filename"`, or `null`). Presence of either marks `is_file: true`.
- **Unsafe filename validation**: Applied to the resolved filename (after RFC 8187 decoding). NUL (`\x00`) or any ASCII control char (`< 0x20` or `0x7f`) always fails with `UNSAFE_FILENAME`. Under `"reject"` (default), any `/` path separator, empty string, `.`, or `..` fails with `UNSAFE_FILENAME`. Under `"sanitize"`, any `..` path segment fails with `UNSAFE_FILENAME`, while plain directory paths (e.g. `/uploads/docs/q3.csv`) are reduced to their final non-empty basename (`q3.csv`), rejecting if the result is empty, `.`, or `..`.
- **Default charset fallback (`_charset_`, RFC 7578 §4.6)**: Initial form `default_charset` is `"utf-8"`. If a non-file part named `_charset_` exists, the first such part's stripped ASCII value sets `default_charset` (normalized to lowercase; unknown codec fails with `INVALID_CHARSET`). Every non-file part whose own `Content-Type` does not declare an explicit `charset` parameter is strictly decoded using `default_charset`; parts with an explicit `charset` keep their own charset (unknown codec -> `INVALID_CHARSET`, strict decode failure -> `DECODE_ERROR`). File parts (`is_file: true`) are never text-decoded (`text: null`) and preserve exact binary `size` and lowercase hex `sha256`.
- **Multi-value fields**: `fields` maps each non-file field `name` to a list of decoded strings in original arrival order (`_charset_` is included as a normal non-file field). File parts do not appear in `fields`.

## Output Contract

```json
[{
  "name": "basic_upload",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse",
      "ok": true,
      "error_code": null,
      "error": null,
      "boundary": "BOUND1",
      "default_charset": "utf-8",
      "part_count": 2,
      "fields": {"title": ["hello"]},
      "parts": [
        {
          "name": "title",
          "filename": null,
          "filename_source": null,
          "content_type": "text/plain",
          "charset": "utf-8",
          "headers": {"content-disposition": ["form-data; name=\"title\""]},
          "is_file": false,
          "size": 5,
          "text": "hello",
          "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
        }
      ]
    }
  ]
}]
```

Protocol/security rejection for an operation returns `ok: false`, non-null `error_code` and `error`, `boundary: null`, `default_charset: null`, `part_count: 0`, `fields: {}`, `parts: []`.
