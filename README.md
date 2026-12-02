# qpackmux

Zero-dependency Node.js (ESM) HTTP/3 QPACK server-side header decoder and encoder-stream state engine following **RFC 9204 (QPACK: Field Compression for HTTP/3)** and **RFC 7541 Appendix B (Static Huffman Code)**.

## Layout
- `src/qpack.mjs`: Exports `decodeSession(session)` and `QpackError`.
- `bin/qpack-inspect.mjs`: CLI decoding one or more QPACK session JSON files.
- `fixtures/`: Sample QPACK session JSON files.
- `tests/test_qpack.mjs`: `node:test` test suite.

## Input JSON Contract
Each JSON file describes a QPACK connection session processed in event order:

```json
{
  "name": "rfc_example",
  "max_table_capacity": 220,
  "events": [
    { "type": "encoder", "hex": "3fbd01c00f7777772e6578616d706c652e636f6d" },
    { "type": "section", "stream_id": 4, "hex": "028010" }
  ]
}
```

- `name` (optional): Case name (defaults to file basename without extension).
- `max_table_capacity` (optional, default `0`): Decoder's advertised `SETTINGS_QPACK_MAX_TABLE_CAPACITY`. Dynamic table capacity starts at `0`.
- `events`: Ordered list of `{ "type": "encoder", "hex": "..." }` (encoder stream instructions) and `{ "type": "section", "stream_id": <int>, "hex": "..." }` (encoded field sections). Whitespace in `hex` is ignored.

## CLI & Output Contract
```bash
node bin/qpack-inspect.mjs fixtures/basic_static.json [more.json ...]
```

Prints a JSON array (argument order) to `stdout` and exits `0` (`2` if no args). Each item has the shape:

```json
{
  "name": "rfc_example",
  "valid": true,
  "error": null,
  "sections": [
    {
      "stream_id": 4,
      "required_insert_count": 1,
      "base": 0,
      "headers": [[":authority", "www.example.com"]],
      "never_indexed": []
    }
  ],
  "table": {
    "capacity": 220,
    "size": 57,
    "insert_count": 1,
    "dropped_count": 0,
    "entries": [{ "abs": 0, "name": ":authority", "value": "www.example.com" }]
  }
}
```

- Strings decode as UTF-8. `never_indexed` lists 0-based indices of field lines with the `N` bit set.
- `table.entries` lists live dynamic entries in ascending `abs` order (`dropped_count .. insert_count - 1`).
- On any RFC 9204 encoder-stream or decompression error (including `required_insert_count > insert_count`), return `{ "name", "valid": false, "error": "<reason>", "sections": [], "table": null }`.
