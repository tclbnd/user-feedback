# treechunk

Zero-dependency Python 3.9 hierarchical RAG document chunker with ATX heading tree breadcrumbs, atomic code-fence/table preservation, word-aligned overlap windows, and exact character + UTF-8 byte offsets.

## CLI & Input JSON

```bash
python3 -B treechunk_check.py fixtures/basic_treechunk.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `chunk`: `{"op": "chunk", "markdown": str, "config"?: Config}`.

`Config` fields (all optional, strictly typed; `bool` never accepted as `int`):
- `parent_max_chars`: `int >= 1` (default `800`).
- `child_max_chars`: `int >= 1` (default `250`), must satisfy `child_max_chars <= parent_max_chars`.
- `child_overlap_chars`: `int >= 0` (default `40`), must satisfy `child_overlap_chars < child_max_chars`.
- `allow_oversize_atomic`: `bool` (default `true`).

Schema violations (non-dict case, non-list `operations`, unknown `op`, non-str `markdown`, non-dict `config`, invalid config types/bounds or unknown config keys) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## Structural Chunking Rules

- ATX headings outside code fences define sections and their `heading_path`; introductory text uses `[]`.
- Parent chunks stay within a section. Children stay within a parent and use word-aligned overlap for text. Fences and tables retain their atomic type.
- Normalize CRLF and CR to LF. Half-open character and UTF-8 byte spans must both recover the exact chunk text from that normalized document.

## Output Contract

- Report: `{"name":str,"valid":bool,"error":str|null,"results":[Result]}`. Results follow operation order.
- Result: `{"op":"chunk","doc_chars":int,"doc_bytes":int,"parents":[Parent],"children":[Child]}`.
- Parent: `{"id":str,"heading_path":list[str],"start_char":int,"end_char":int,"start_byte":int,"end_byte":int,"text":str,"child_ids":list[str]}`.
- Child: `{"id":str,"parent_id":str,"heading_path":list[str],"unit_type":str,"atomic":bool,"oversized":bool,"start_char":int,"end_char":int,"start_byte":int,"end_byte":int,"text":str}`.
- `unit_type` is `paragraph`, `code_fence` or `table`. Arrays and `child_ids` follow document order; IDs are `p0`, `p1`, … and `c0`, `c1`, … respectively.
