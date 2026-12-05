# yamlcore

Zero-dependency Python 3.9 YAML 1.2 Core Schema parser supporting block/flow collections, block scalars (`|`/`>` with chomping and indent indicators), anchors/aliases with cycle and expansion-bomb protection, merge keys (`<<`), and multi-document streams.

## Layout

- `yamlcore/__init__.py`, `yamlcore/parser.py`, `yamlcore/scalars.py`: Exports `YamlSchemaError`, `YamlParseError`, `parse_yaml_stream`, `evaluate_case`.
- `yaml_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_yaml.json`, `strict_yaml12.json`); `tests/test_yamlcore.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B yaml_check.py fixtures/basic_yaml.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse_stream`: `{"op": "parse_stream", "yaml": str, "max_expanded_nodes"?: int >= 1 (default 1000)}`. Parses all YAML documents in `yaml`. YAML syntax/semantic errors do NOT fail case schema; they return `{"op": "parse_stream", "ok": false, "error_code": str, "error": str, "documents": []}`.

Schema violations (non-dict case, non-list `operations`, unknown `op`, non-string `yaml`, `bool` or `< 1` `max_expanded_nodes`) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## YAML 1.2 Core Schema Rules Summary

- **Indentation, Comments & Errors**:
  - Leading `\t` used for block indentation is forbidden (`TAB_INDENTATION`).
  - Misaligned sibling keys or sequence items fail with `INVALID_INDENTATION`.
  - Duplicate keys within the same mapping (block or flow) fail with `DUPLICATE_KEY`.
  - `#` starts a comment only at line start or when preceded by whitespace (outside quotes).
  - Unclosed quotes/flow brackets or malformed syntax fail with `SYNTAX_ERROR`.
- **Core Schema Scalars (unquoted plain scalars)**:
  - Booleans: ONLY `true`, `True`, `TRUE` -> `true`; `false`, `False`, `FALSE` -> `false`. YAML 1.1 words (`yes`, `no`, `on`, `off`, `y`, `n`) MUST remain plain strings.
  - Null: `null`, `Null`, `NULL`, `~`, or empty value -> `null`.
  - Integers: `[-+]?[0-9]+` (base 10, so `010` is `10`), `0o[0-7]+` (octal), `0x[0-9a-fA-F]+` (hex).
  - Floats: finite decimal/scientific floats (`[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?` containing `.` or `e`/`E`). Non-finite YAML float literals (`.inf`, `-.inf`, `+.inf`, `.Inf`, `.INF`, `.nan`, `.NaN`, `.NAN`) are rejected with `NON_FINITE_FLOAT`.
  - Single-quoted `'...'`: literal except `''` -> `'`. Double-quoted `"..."`: escapes `\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, `\0`, `\uXXXX`. Quoted values are always strings.
- **Block Scalars (`|` literal, `>` folded)**:
  - Header may include chomping (`-` strip, default clip, `+` keep) and explicit indent indicator `1..9` in either order (e.g. `|2-`, `|-2`, `>+`).
  - `|` keeps every line break; `>` folds single line breaks between normal (base-indented) non-empty lines into spaces while preserving blank-line breaks and breaks adjacent to more-indented lines.
  - Chomping: `-` removes all trailing newlines; default clip keeps one trailing newline if content is non-empty (else `""`); `+` keeps all trailing newlines.
- **Flow Collections**:
  - Supports `[...]` and `{...}` (including nested and empty collections); enforces `DUPLICATE_KEY` in flow mappings and rejects malformed/unclosed syntax (`SYNTAX_ERROR`).
- **Anchors (`&name`), Aliases (`*name`), Merge Keys (`<<`) & Safety**:
  - Anchors are scoped per document (cleared across `---`). Referencing an undefined alias fails with `UNDEFINED_ALIAS`.
  - Direct or indirect cyclic alias references fail with `ALIAS_CYCLE`.
  - Total expanded AST/value nodes across a document must not exceed `max_expanded_nodes` (default `1000`), else fails with `ALIAS_EXPANSION_LIMIT`.
  - Merge key `<<`: value must be a mapping or a list of mappings (else `INVALID_MERGE`). Explicit keys in the host mapping take precedence over merged keys; earlier mappings in `<<: [m1, m2]` take precedence over later ones.
- **Multi-document Streams**:
  - `---` starts a new document; `...` ends the current document. Empty/comment-only segments between markers are ignored.

## Output Contract

```json
[{
  "name": "basic_yaml",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse_stream",
      "ok": true,
      "error_code": null,
      "error": null,
      "documents": [{"service": "api", "ports": [8080, 8443]}]
    }
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
