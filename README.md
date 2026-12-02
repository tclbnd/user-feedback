# cmarkrag

Zero-dependency Python 3.9 CommonMark 0.31.2 / GFM block parser and byte-exact RAG chunker.

## Layout

- `cmarkrag/__init__.py`, `cmarkrag/chunker.py`: Exports `parse_blocks`, `chunk_markdown`, `ChunkError`.
- `rag_chunk.py`: CLI; `fixtures/`: `.md` samples; `tests/test_cmarkrag.py`: `unittest` suite.

## CLI

```bash
python3 -B rag_chunk.py [--max-bytes N] <doc.md> [doc2.md ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` on invalid args. Default `--max-bytes` is `256`.

## Contract

`chunk_markdown(raw_bytes, max_bytes=256)` parses unmodified raw UTF-8 bytes (preserving `\r\n`, `\n`, `\r` and multi-byte UTF-8). Invalid UTF-8 or `max_bytes <= 0` raises `ChunkError`.

- **Blocks** (CommonMark 0.31.2 & GFM Tables): ATX headings (0–3 leading spaces, 1–6 `#`, closing `#` stripped only after space/tab), fenced code (`` ` ``/`~` len `>=3`, no `` ` `` in backtick info string, closing fence same char `>=` length + trailing spaces only or EOF), 4-column indented code (inside fenced/indented code, `#` and `|` never trigger headings/tables), and GFM tables (matching header/delimiter columns; unescaped `|` splits cells except inside inline backtick code spans and `\|` -> `|`; `\\|` keeps `\\` and splits; data rows truncate excess and pad `""`).
- **Offsets & chunks**: Each block/chunk reports `[byte_start, byte_end)` on `raw_bytes` (first line start to last line end before line ending), so `raw_bytes[byte_start:byte_end].decode("utf-8") == text`. ATX headings update `heading_path` and start a new chunk; consecutive same-path blocks merge while `next.byte_end - chunk.byte_start <= max_bytes`; single blocks are never split.

Valid report:

```json
{
  "file": "fixtures/basic_notes.md", "valid": true, "total_bytes": 64, "max_bytes": 256,
  "heading_count": 1, "block_count": 2, "chunk_count": 1,
  "blocks": [{"type": "heading", "level": 1, "title": "Intro", "heading_path": ["Intro"], "byte_start": 0, "byte_end": 7, "text": "# Intro"}],
  "chunks": [{"index": 0, "heading_path": ["Intro"], "block_types": ["heading", "paragraph"], "byte_start": 0, "byte_end": 63, "byte_len": 63, "tables": [], "text": "..."}]
}
```

- `fenced_code` adds `"language"`; `indented_code` marks a 4-space indented block; `table` adds `"table": {"headers", "alignments", "rows"}` (also in chunk `"tables"`). All offsets are byte spans into the unmodified input, so a block/chunk larger than `max_bytes` (a single block is never split) still round-trips via `raw_bytes[byte_start:byte_end].decode("utf-8") == text` under any line ending.
- Invalid report: `{"file": "...", "valid": false, "error": "<message>"}`.
