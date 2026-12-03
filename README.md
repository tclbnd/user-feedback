# weblink

Zero-dependency Python 3.9 RFC 8288 Web Linking (`Link` header) parser, RFC 3986 relative URI & `anchor` resolver, RFC 8187 `title*` decoder, multi-relation indexer, and canonical serializer.

## Layout

- `weblink/__init__.py`, `weblink/parser.py`, `weblink/resolver.py`: Exports `LinkParseError`, `decode_ext_value`, `encode_ext_value`, `normalize_rel`, `resolve_uri`, `parse_link_headers`, `build_link_index`, `query_links`, `serialize_links`, `evaluate_case`.
- `link_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_links.json`, `strict_rfc8288.json`); `tests/test_weblink.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B link_check.py fixtures/basic_links.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse`: `{"op": "parse", "headers": str | list[str], "base_url": str}`. Parses one or more `Link` header values against `base_url` and returns `links` plus `index` (`by_rel` and `by_context`).
  - `query`: `{"op": "query", "headers": str | list[str], "base_url": str, "rel"?: str, "context"?: str}`. Parses headers and returns matching links filtered by normalized `rel` and/or resolved `context` URI.
  - `serialize`: `{"op": "serialize", "headers"?: str | list[str], "base_url"?: str, "links"?: list[dict]}`. If `headers` is supplied, parses against `base_url` first and re-serializes; otherwise serializes `links` directly into a canonical `Link` header string.

Schema or syntax errors (non-object case, unknown `op`, invalid `headers` type, missing/non-absolute `base_url`, unclosed `<uri-ref>`, nested `<`, unclosed `"quoted"`, malformed parameter names/syntax) return `valid: false` with exit code `1`.

## RFC 8288, RFC 8187 & RFC 3986 Rules

- **Multi-header merging & `<uri-ref>` isolation (RFC 8288 §3)**:
  - `headers` accepts a single `str` or `list[str]` processed in order. Empty comma-separated elements (e.g. `, ,`) are skipped per HTTP `#rule`.
  - Characters inside `<...>` — including commas `,`, semicolons `;`, quotes `"`, and spaces — are strictly isolated as part of `raw_target` and never split as link/parameter delimiters. Missing `<`, nested `<`, or unclosed `>` raises `LinkParseError`.
- **Target parameters (`link-param`)**:
  - Supports `key=token`, `key="quoted-string"` (unescaping `\"` and `\\`), empty values `key=`, and valueless parameters `key` (stored as `""`). Parameter names are normalized to lowercase.
- **RFC 8288 §3.3 duplicate attribute rules**:
  - Single-valued attributes (`rel`, `anchor`, `media`, `title`, `title*`, `type`): only the **first** occurrence on a link is kept; all subsequent duplicates on the same link are ignored.
  - Multi-valued attributes (`hreflang` and all custom extension parameters): all occurrences are preserved in order as lists.
- **Relation types (`rel`)**:
  - A link without a `rel` parameter (or with empty/whitespace-only `rel`) is discarded per RFC 8288 §3.3.
  - `rel` values are split on ASCII whitespace (` ` / `\t`) into multiple relation types (deduplicated preserving order).
  - Registered relation types matching `^[A-Za-z][A-Za-z0-9.-]*$` are normalized to lowercase (`NEXT` -> `next`, `Edit-Media` -> `edit-media`). Extension URI relation types (e.g. `https://example.com/rels/AuditLog`, `urn:example:Custom`) preserve their exact case.
- **Relative target URI & `anchor` context resolution (RFC 3986 §5, RFC 8288 §3.1–§3.2)**:
  - `base_url` must be an absolute URI (`^[A-Za-z][A-Za-z0-9+.-]*:`). Default context URI is `base_url` with dot-segments normalized.
  - Target `<uri-ref>` is **always** resolved relative to `base_url` (never relative to `anchor`), with full RFC 3986 `.`/`..` dot-segment removal, query string, fragment, and scheme-relative handling.
  - When `anchor` is present, its value is resolved relative to `base_url` and replaces the link's `context` URI.
- **RFC 8187 `title*` extended parameter decoding**:
  - Format: `charset'language'value-chars` (exactly two `'`). Supports `UTF-8` and `ISO-8859-1` (case-insensitive). `language` may be empty (`title_lang: null`) or a BCP 47 tag.
  - `value-chars` allows only RFC 8187 `attr-char` and valid `%HH` hex escapes; `+` is literal `+` (never a space). Invalid charset, malformed percent-escapes, or invalid byte sequences invalidate `title*` and fall back to `title` (if present).
  - Valid `title*` takes precedence over `title` and sets `title_lang`.
- **Indexing & canonical serialization**:
  - `index.by_rel` maps sorted `rel` strings to ordered lists of `{"target", "context", "title", "index"}`.
  - `index.by_context` maps sorted `context` URIs to ordered lists of `{"target", "rels", "index"}`.
  - Canonical `serialize_links` formats each link as `<target>` followed by parameters in fixed order: `rel="..."`, `anchor="..."` (omitted when equal to normalized `base_url`), repeated `hreflang=...`, `media=...`, `title*` (when `title_lang` is set or `title` has non-ASCII/control chars, encoded as `UTF-8'<lang>'<rfc8187>` with uppercase `%XX`) or `title="..."`, `type="..."`, then sorted `extensions` (`; key` when `""`, `; key=token` for HTTP tokens, else `; key="escaped"`), joined by `", "`.

## Output Contract

```json
[{
  "name": "basic_links",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse",
      "links": [
        {
          "target": "https://api.example.com/v1/items?page=2",
          "raw_target": "/v1/items?page=2",
          "context": "https://api.example.com/v1/items?page=1",
          "rels": ["next"],
          "title": "Next Page",
          "title_lang": null,
          "type": "application/json",
          "media": null,
          "hreflang": [],
          "extensions": {}
        }
      ],
      "index": {
        "by_rel": {"next": [{"target": "https://api.example.com/v1/items?page=2", "context": "https://api.example.com/v1/items?page=1", "title": "Next Page", "index": 0}]},
        "by_context": {"https://api.example.com/v1/items?page=1": [{"target": "https://api.example.com/v1/items?page=2", "rels": ["next"], "index": 0}]}
      }
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
