import re


class ChunkError(ValueError):
    pass


def parse_blocks(raw_bytes):
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ChunkError("Input must be bytes")
    try:
        text = bytes(raw_bytes).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChunkError(f"Invalid UTF-8 input: {exc}") from exc

    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    blocks = []
    stack = []
    offset = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        line_start = offset
        line_end = offset + len(line)
        offset = line_end + 1
        if not line.strip():
            i += 1
            continue

        m = re.match(r"^\s*(#{1,6})\s*(.*)$", line)
        if m:
            level = len(m.group(1))
            title = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            blocks.append({
                "type": "heading", "level": level, "title": title,
                "heading_path": [t for _, t in stack],
                "byte_start": line_start, "byte_end": line_end, "text": line,
            })
            i += 1
            continue

        if "|" in line and i + 1 < len(lines) and "---" in lines[i + 1]:
            headers = [c.strip() for c in line.strip().strip("|").split("|")]
            delim_cells = [c.strip() for c in lines[i + 1].strip().strip("|").split("|")]
            aligns = ["none" for _ in delim_cells]
            rows = []
            block_end = line_end + 1 + len(lines[i + 1])
            offset = block_end + 1
            j = i + 2
            while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                block_end = offset + len(lines[j])
                offset = block_end + 1
                j += 1
            blocks.append({
                "type": "table", "heading_path": [t for _, t in stack],
                "table": {"headers": headers, "alignments": aligns, "rows": rows},
                "byte_start": line_start, "byte_end": block_end,
                "text": normalized[line_start:block_end],
            })
            i = j
            continue

        para_lines = [line]
        block_end = line_end
        j = i + 1
        while j < len(lines) and lines[j].strip() and not re.match(r"^\s*#{1,6}\s*", lines[j]):
            para_lines.append(lines[j])
            block_end = offset + len(lines[j])
            offset = block_end + 1
            j += 1
        blocks.append({
            "type": "paragraph", "heading_path": [t for _, t in stack],
            "byte_start": line_start, "byte_end": block_end,
            "text": "\n".join(para_lines),
        })
        i = j
    return blocks


def chunk_markdown(raw_bytes, max_bytes=256):
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ChunkError("max_bytes must be a positive integer")
    blocks = parse_blocks(raw_bytes)
    normalized = bytes(raw_bytes).decode("utf-8").replace("\r\n", "\n")
    chunks = []
    cur = None

    def flush():
        if cur is None:
            return
        bs, be = cur["byte_start"], cur["byte_end"]
        txt = normalized[bs:be]
        if len(txt) <= max_bytes:
            chunks.append({
                "index": len(chunks), "heading_path": list(cur["heading_path"]),
                "block_types": list(cur["block_types"]), "byte_start": bs, "byte_end": be,
                "byte_len": be - bs, "tables": list(cur["tables"]), "text": txt,
            })
        else:
            for pos in range(0, len(txt), max_bytes):
                piece = txt[pos : pos + max_bytes]
                chunks.append({
                    "index": len(chunks), "heading_path": list(cur["heading_path"]),
                    "block_types": list(cur["block_types"]), "byte_start": bs + pos,
                    "byte_end": bs + pos + len(piece), "byte_len": len(piece),
                    "tables": list(cur["tables"]) if pos == 0 else [], "text": piece,
                })

    for blk in blocks:
        if blk["type"] == "heading":
            flush()
            cur = {
                "heading_path": blk["heading_path"], "block_types": [blk["type"]],
                "byte_start": blk["byte_start"], "byte_end": blk["byte_end"], "tables": [],
            }
        elif cur is not None and cur["heading_path"] == blk["heading_path"] and blk["byte_end"] - cur["byte_start"] <= max_bytes:
            cur["block_types"].append(blk["type"])
            cur["byte_end"] = blk["byte_end"]
            if blk["type"] == "table":
                cur["tables"].append(blk["table"])
        else:
            flush()
            cur = {
                "heading_path": blk["heading_path"], "block_types": [blk["type"]],
                "byte_start": blk["byte_start"], "byte_end": blk["byte_end"],
                "tables": [blk["table"]] if blk["type"] == "table" else [],
            }
    flush()
    return {
        "valid": True, "total_bytes": len(raw_bytes), "max_bytes": max_bytes,
        "heading_count": sum(1 for b in blocks if b["type"] == "heading"),
        "block_count": len(blocks), "chunk_count": len(chunks),
        "blocks": blocks, "chunks": chunks,
    }
