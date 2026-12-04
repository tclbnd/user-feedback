# csvsel

Zero-dependency Python 3.9 RFC 4180 streaming CSV parser, RFC 7111 fragment coordinate selector (`row` / `col` / `cell`), and spreadsheet formula-injection safe exporter.

## Layout

- `csvsel/__init__.py`, `csvsel/parser.py`, `csvsel/fragment.py`: Exports `CsvSpecError`, `StreamingCsvParser`, `parse_csv`, `parse_fragment`, `select_csv`, `sanitize_cell`, `export_csv`, `run_pipeline`, `evaluate_case`.
- `csv_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_csv.json`, `strict_rfc4180_7111.json`); `tests/test_csvsel.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B csv_check.py fixtures/basic_csv.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any case fails schema/read validation, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse`: `{"op": "parse", "data"?: str, "chunks"?: list[str], "header"?: bool, "strict_columns"?: bool, "strip_bom"?: bool}`. Exactly one of `data` or `chunks` must be provided. Defaults: `header=false`, `strict_columns=true`, `strip_bom=true`.
  - `select`: `{"op": "select", "data"?: str, "chunks"?: list[str], "fragment": str, "strict_columns"?: bool, "strip_bom"?: bool}`. Parses CSV first, then evaluates RFC 7111 `fragment`.
  - `export`: `{"op": "export", "rows": list[list[str]], "header"?: list[str]|null, "sanitize"?: bool, "allow_negative_numbers"?: bool, "crlf"?: bool}`. Defaults: `sanitize=true`, `allow_negative_numbers=false`, `crlf=true`. `rows` must be rectangular (and match `header` column width when `header` is non-null).
  - `pipeline`: `{"op": "pipeline", "data"?: str, "chunks"?: list[str], "fragment": str, "sanitize"?: bool, "allow_negative_numbers"?: bool, "strict_columns"?: bool, "strip_bom"?: bool, "crlf"?: bool}`. Runs streaming parse -> fragment selection -> sanitized RFC 4180 export.

Invalid case schemas (non-dict case, non-list `operations`, unknown `op`, missing/both `data` and `chunks`, non-str elements in `chunks`, bool where int/str/list expected or non-bool flags, non-rectangular `export` rows, empty `header` list on `export`) produce `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 4180, RFC 7111 & Sanitization Rules

- **Streaming RFC 4180 parsing (`StreamingCsvParser` / `parse_csv`)**:
  - **UTF-8 BOM**: When `strip_bom=true` (default), strip at most one leading `\ufeff` at the very start of the stream (even when preceded by empty chunks in `chunks`), and report `bom_stripped: true` if removed (`false` otherwise). When `strip_bom=false`, keep `\ufeff` verbatim. Internal `\ufeff` characters are never stripped.
  - **Quoted fields**: A field enters quoted mode only when `"` is the very first character of the field (immediately after record start or `,`, with no leading whitespace). Inside quotes, commas, `\r`, `\n`, and `\r\n` are preserved verbatim; `""` unescapes to a single `"`. After the closing `"`, only `,`, `\r\n`, `\n`, or EOF is allowed; any other character (including space) fails with `CHAR_AFTER_QUOTE`. Reaching EOF inside quotes fails with `UNTERMINATED_QUOTE`.
  - **Unquoted fields**: Preserve leading/trailing spaces verbatim. Any `"` inside an unquoted field (including ` "x"` after leading space) fails with `UNEXPECTED_QUOTE`.
  - **Line endings & streaming boundaries**: Accept `\r\n` and `\n` as record delimiters, preserving seamless state across arbitrary chunk splits (splitting `\r` and `\n`, splitting `""`, or splitting multiline quoted fields). A bare `\r` outside quotes (not followed by `\n`, including at EOF) fails with `BARE_CR`. An optional single trailing newline terminates the last record without creating a phantom empty record; consecutive newlines create an empty single-field record `[""]`. Empty input (after optional BOM removal) yields `header: null, rows: [], row_count: 0, column_count: 0`.
  - **Strict column alignment**: When `strict_columns=true` (default), every record must have the exact same field count as the first record; any mismatch fails with `COLUMN_MISMATCH`. When `strict_columns=false`, ragged records are allowed and `column_count` reports the first record's width.
- **RFC 7111 fragment selection (`parse_fragment` / `select_csv`)**:
  - Format: optional leading `#`, followed by `<selection>` and optional `;header=<present|absent>` (default `absent`). Keywords (`row`, `col`, `cell`, `header`, `present`, `absent`) are case-insensitive and normalized to lowercase. No extra whitespace, duplicate parameters, unknown parameters, trailing semicolons, or empty `#` are permitted; any syntax violation fails with `INVALID_FRAGMENT`.
  - **Header baseline**:
    - `header=absent` (default): all physical records are 1-based data rows (`row=1` is physical record 1), and `selected_header` is `null`.
    - `header=present`: physical record 1 is the header record (not a data row), and data row indexing starts at physical record 2 as 1-based `row=1`. For `row=` selection, `selected_header` is the full header (when document is non-empty); for `col=` and `cell=` selection, `selected_header` is projected to `selected_cols` (`[]` when no columns are selected).
  - **Range grammar**: Indices must be positive canonical integers (`[1-9][0-9]*`, no `0`, no leading zeros like `01`, no signs).
    - `row=<r>(,<r>)*` and `col=<r>(,<r>)*`: each `<r>` is `N`, `N-M` (`N <= M`), or `N-*` (from `N` to end; standalone `*` or `*-N` is invalid). Reversed bounds (`M < N`) fail with `INVALID_FRAGMENT`. Multiple ranges are clamped to `[1..total]` (dropping completely out-of-bounds ranges), sorted, and merged into deduplicated ascending 1-based indices. For `col=`, if all ranges are out of bounds (`selected_cols == []`), `selected_rows` and `rows` are both `[]`.
    - `cell=<cr>(,<cr>)*`: each `<cr>` is either a single cell `R,C` or a rectangle `R1,C1-R2,C2` where `R2` and/or `C2` may be `*` (when numeric, `R1 <= R2` and `C1 <= C2` are required). Multiple cell ranges are clamped to data bounds, unioned, and returned as `cells` sorted by `(row, col)`. `selected_rows` and `selected_cols` are the sorted unique 1-based row/column coordinates present in `cells`, and `rows` is the rectangular matrix over `selected_rows x selected_cols` (unselected gaps in non-rectangular multi-cell unions are filled with `""`).
- **Formula-injection sanitization & RFC 4180 export (`sanitize_cell` / `export_csv`)**:
  - When `sanitize=true` (default), inspect every non-empty exported cell (including header cells): if its first character is in `{'=', '+', '-', '@', '\t', '\r'}`, prepend a single ASCII apostrophe `'` unless `allow_negative_numbers=true` and the entire cell strictly matches `^-[0-9]+(\.[0-9]+)?$` (for example `-42.5`, `-0`, `-100` stay untouched, whereas `-1+1`, `-=1`, `- 42`, `--5`, `-.5`, `+42.5`, `=1` are still prefixed with `'`). Count every modified cell in `sanitized_count`.
  - RFC 4180 serialization quotes any cell containing `,`, `"`, `\r`, or `\n` (doubling internal `"` to `""`), joins rows with `\r\n` (`crlf=true`) or `\n` (`crlf=false`), and terminates every output row with that delimiter (`""` if zero total rows).

## Output Contract

```json
[{
  "name": "basic_csv",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse", "ok": true, "bom_stripped": false,
      "header": ["id", "name", "score"],
      "rows": [["1", "alice", "95"], ["2", "bob", "88"]],
      "row_count": 2, "column_count": 3, "error_code": null
    },
    {
      "op": "select", "ok": true, "kind": "row", "header_mode": "absent",
      "selected_header": null, "selected_rows": [1, 2], "selected_cols": [1, 2, 3],
      "rows": [["id", "name", "score"], ["1", "alice", "95"]],
      "cells": null, "error_code": null
    },
    {
      "op": "export", "ok": true,
      "csv": "id,name\r\n1,alice\r\n",
      "row_count": 1, "sanitized_count": 0, "error_code": null
    }
  ]
}]
```

Failed parse/select/pipeline operations keep `valid: true` at case level and return `ok: false` with deterministic `error_code` (`UNTERMINATED_QUOTE`, `CHAR_AFTER_QUOTE`, `UNEXPECTED_QUOTE`, `BARE_CR`, `COLUMN_MISMATCH`, `INVALID_FRAGMENT`).
Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
