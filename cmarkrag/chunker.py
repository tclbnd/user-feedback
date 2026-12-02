"""CommonMark 0.31.2 / GFM block parser and byte-exact RAG chunker.

The parser works on *unmodified* raw UTF-8 bytes.  Text is decoded once for
syntax analysis while every reported offset is tracked in byte space, so that
``raw_bytes[byte_start:byte_end].decode("utf-8") == text`` always holds even
when the document uses CRLF/CR line endings or multi-byte UTF-8 characters.
"""

import re


class ChunkError(ValueError):
    """Raised for invalid input (bad UTF-8, non-positive ``max_bytes`` ...)."""


_ATX_RE = re.compile(r"(#{1,6})(?:[ \t]+(.*))?$")
_FENCE_OPEN_RE = re.compile(r"(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"(`{3,}|~{3,})[ \t]*$")
_DELIM_CELL_RE = re.compile(r":?-+:?$")


# --------------------------------------------------------------------------- #
# Low level helpers
# --------------------------------------------------------------------------- #
def _split_lines(raw):
    """Split raw bytes into ``(text, byte_start, byte_end, ending_len)``.

    ``byte_end`` is the end of the line content *before* the line ending and
    ``ending_len`` is the length (0/1/2) of the consumed line ending.  All
    three CommonMark line endings (``\\r\\n``, ``\\n``, ``\\r``) are handled.
    """
    out = []
    pos = 0
    n = len(raw)
    while pos < n:
        start = pos
        nl = raw.find(b"\n", pos)
        cr = raw.find(b"\r", pos)
        if nl == -1 and cr == -1:
            end = n
            pos = n
            ending = 0
        elif nl == -1 or (cr != -1 and cr < nl):
            end = cr
            if nl == cr + 1:
                pos = cr + 2
                ending = 2
            else:
                pos = cr + 1
                ending = 1
        else:
            end = nl
            pos = nl + 1
            ending = 1
        out.append((raw[start:end].decode("utf-8"), start, end, ending))
    return out


def _is_blank(line_text):
    # CommonMark: a line containing no characters other than spaces/tabs.
    return all(ch in " \t" for ch in line_text)


def _leading_spaces(text):
    n = 0
    for ch in text:
        if ch == " ":
            n += 1
        else:
            break
    return n


def _code_indent(text):
    """CommonMark indent width: spaces count 1, tabs advance to next tab stop."""
    width = 0
    for ch in text:
        if ch == " ":
            width += 1
        elif ch == "\t":
            width += 4 - (width % 4)
        else:
            break
    return width


def _match_atx(line):
    """Return ``(level, title)`` for an ATX heading or ``None``.

    CommonMark 0.31.2: 0-3 leading spaces, 1-6 ``#``, then end of line or
    space/tab.  A closing sequence of ``#`` (optionally escaped) followed only
    by spaces/tabs is stripped; everything else remains part of the title.
    """
    indent = _leading_spaces(line)
    if indent > 3:
        return None
    rest = line[indent:]
    m = _ATX_RE.match(rest)
    if not m:
        return None
    level = len(m.group(1))
    content = m.group(2) or ""

    # Strip an optional closing sequence of # characters.  Each # may be
    # backslash-escaped; the sequence must start at line start or after a
    # space/tab.  An escaped \# terminates the sequence and is kept literally.
    k = len(content)
    while k > 0 and content[k - 1] in " \t":
        k -= 1
    cut = k
    while cut > 0 and content[cut - 1] == "#":
        cut -= 1
    if cut < k and (cut == 0 or content[cut - 1] in " \t\\"):
        end = cut
        if cut > 0 and content[cut - 1] == "\\":
            end = cut + 1  # keep the escaped \# (backslash + one hash)
        while end > 0 and content[end - 1] in " \t":
            end -= 1
        content = content[:end]
    return level, content.strip()


def _match_fence_open(line):
    """Return ``(char, run_len, indent, info)`` for a fence opener or ``None``."""
    indent = _leading_spaces(line)
    if indent > 3:
        return None
    m = _FENCE_OPEN_RE.match(line[indent:])
    if not m:
        return None
    fence, info = m.group(1), m.group(2)
    char = fence[0]
    if char == "`" and "`" in info:
        # Backtick info strings must not contain any backtick.
        return None
    return char, len(fence), indent, info.strip()


def _match_fence_close(line, opener):
    """True when *line* closes the fence described by *opener*."""
    char, run_len, _open_indent = opener
    indent = _leading_spaces(line)
    if indent > 3:
        return None
    m = _FENCE_CLOSE_RE.match(line[indent:])
    if not m:
        return None
    fence = m.group(1)
    return fence[0] == char and len(fence) >= run_len


# --------------------------------------------------------------------------- #
# GFM table helpers
# --------------------------------------------------------------------------- #
def _scan_pipes(text):
    """Return indices of *active* pipe characters in a table row.

    Pipes inside inline backtick code spans and escaped pipes (``\\|``) are
    inactive.  Backslash runs are counted so that ``\\\\|`` stays active while
    ``\\|`` does not.
    """
    pipes = []
    in_code = False
    code_len = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_code:
            if ch == "`":
                run = 0
                while i < n and text[i] == "`":
                    run += 1
                    i += 1
                if run == code_len:
                    in_code = False
                continue
            i += 1
            continue
        if ch == "`":
            run = 0
            while i < n and text[i] == "`":
                run += 1
                i += 1
            in_code = True
            code_len = run
            continue
        if ch == "\\":
            run = 0
            while i < n and text[i] == "\\":
                run += 1
                i += 1
            if i < n and text[i] == "|" and run % 2 == 1:
                i += 1  # escaped pipe -> inactive
            continue
        if ch == "|":
            pipes.append(i)
        i += 1
    return pipes


def _split_row(text):
    """Split a GFM table row into raw cell strings (no trimming yet)."""
    pipes = _scan_pipes(text)
    if not pipes:
        return [text], False, False
    cells = []
    start = 0
    for p in pipes:
        cells.append(text[start:p])
        start = p + 1
    cells.append(text[start:])
    lead = all(ch in " \t" for ch in text[:pipes[0]])  # active pipe before content
    trail = all(c in " \t" for c in text[pipes[-1] + 1:])  # active pipe at row end
    if lead:
        cells = cells[1:]
    if trail:
        cells = cells[:-1]
    return cells, lead, trail


def _unescape_cell(cell):
    """``\\|`` -> ``|`` (removing one backslash); other backslashes are kept.

    ``\\\\|`` keeps its backslashes and splits; ``\\\\\\|`` -> ``\\\\|`` text.
    """
    out = []
    i = 0
    n = len(cell)
    while i < n:
        ch = cell[i]
        if ch == "\\":
            run = 0
            j = i
            while j < n and cell[j] == "\\":
                run += 1
                j += 1
            if j < n and cell[j] == "|" and run % 2 == 1:
                out.append("\\" * (run - 1))
                out.append("|")
                i = j + 1
                continue
            out.append(cell[i:j])
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_row(text):
    """Return trimmed, unescaped cell values for a GFM table row."""
    cells, _lead, _trail = _split_row(text)
    return [_unescape_cell(c.strip(" \t")) for c in cells]


def _parse_delimiter(text):
    """Return alignments for a GFM delimiter row or ``None`` when invalid."""
    cells, _lead, _trail = _split_row(text)
    aligns = []
    for cell in cells:
        c = cell.strip(" \t")
        if not _DELIM_CELL_RE.match(c):
            return None
        left = c.startswith(":")
        right = c.endswith(":")
        if left and right:
            aligns.append("center")
        elif right:
            aligns.append("right")
        elif left:
            aligns.append("left")
        else:
            aligns.append("none")
    return aligns


def _is_table_start(lines, idx):
    """GFM: a header row followed by a matching delimiter row."""
    if idx + 1 >= len(lines) or _is_blank(lines[idx][0]) or _is_blank(lines[idx + 1][0]):
        return False
    header, h_lead, h_trail = _split_row(lines[idx][0])
    if not (h_lead or h_trail) or len(header) < 2:
        return False
    if _leading_spaces(lines[idx][0]) > 3 or _leading_spaces(lines[idx + 1][0]) > 3:
        return False
    aligns = _parse_delimiter(lines[idx + 1][0])
    if aligns is None:
        return False
    delim_cells, d_lead, d_trail = _split_row(lines[idx + 1][0])
    if not (d_lead or d_trail):
        return False
    return len(aligns) == len(delim_cells) == len(header)


# --------------------------------------------------------------------------- #
# Block parser
# --------------------------------------------------------------------------- #
def parse_blocks(raw_bytes):
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ChunkError("Input must be bytes")
    try:
        raw = bytes(raw_bytes)
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ChunkError(f"Invalid UTF-8 input: {exc}") from exc

    lines = _split_lines(raw)
    blocks = []
    stack = []  # (level, title) heading hierarchy
    i = 0
    n = len(lines)

    def path():
        return [t for _lvl, t in stack]

    def emit(kind, start_line, end_line_idx, extra=None):
        bs = lines[start_line][1]
        be = lines[end_line_idx][2]
        text = raw[bs:be].decode("utf-8")
        block = {
            "type": kind,
            "heading_path": path(),
            "byte_start": bs,
            "byte_end": be,
            "text": text,
        }
        if extra:
            block.update(extra)
        blocks.append(block)

    while i < n:
        text, _bs, _be, _el = lines[i]

        if _is_blank(text):
            i += 1
            continue

        # ATX heading ------------------------------------------------------- #
        atx = _match_atx(text)
        if atx is not None:
            level, title = atx
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            blocks.append({
                "type": "heading", "level": level, "title": title,
                "heading_path": path(),
                "byte_start": lines[i][1], "byte_end": lines[i][2],
                "text": text,
            })
            i += 1
            continue

        # Fenced code block ------------------------------------------------- #
        opener = _match_fence_open(text)
        if opener is not None:
            char, run_len, indent, info = opener
            j = i + 1
            close_idx = -1
            while j < n:
                if _match_fence_close(lines[j][0], (char, run_len, indent)):
                    close_idx = j
                    break
                j += 1
            end_idx = close_idx if close_idx != -1 else n - 1
            language = info.split()[0] if info.split() else ""
            emit("fenced_code", i, end_idx, {"language": language})
            i = end_idx + 1
            continue

        # Indented code block (CommonMark: cannot interrupt a paragraph) ---- #
        if _code_indent(text) >= 4:
            j = i
            while j < n:
                cur = lines[j][0]
                if _is_blank(cur):
                    k = j + 1
                    while k < n and _is_blank(lines[k][0]):
                        k += 1
                    if k >= n:
                        break
                    if _code_indent(lines[k][0]) >= 4:
                        j = k
                        continue
                    break
                if _code_indent(cur) >= 4:
                    j += 1
                    continue
                break
            while j > i and _is_blank(lines[j - 1][0]):
                j -= 1
            emit("indented_code", i, j - 1)
            i = j
            continue

        # GFM table --------------------------------------------------------- #
        if _is_table_start(lines, i):
            header_cells = _parse_row(text)
            aligns = _parse_delimiter(lines[i + 1][0])
            width = len(header_cells)
            rows = []
            j = i + 2
            while j < n:
                row_text = lines[j][0]
                if _is_blank(row_text):
                    break
                if (_match_atx(row_text) is not None
                        or _match_fence_open(row_text) is not None):
                    break
                _row_cells, lead, trail = _split_row(row_text)
                if not (lead or trail):
                    break
                values = _parse_row(row_text)
                if len(values) > width:
                    values = values[:width]
                elif len(values) < width:
                    values = values + [""] * (width - len(values))
                rows.append(values)
                j += 1
            emit("table", i, j - 1, {
                "table": {
                    "headers": header_cells,
                    "alignments": aligns,
                    "rows": rows,
                }
            })
            i = j
            continue

        # Paragraph --------------------------------------------------------- #
        j = i + 1
        while j < n:
            cur = lines[j][0]
            if _is_blank(cur):
                break
            if (_match_atx(cur) is not None
                    or _match_fence_open(cur) is not None
                    or _is_table_start(lines, j)):
                break
            j += 1
        emit("paragraph", i, j - 1)
        i = j

    return blocks


# --------------------------------------------------------------------------- #
# Chunking
# --------------------------------------------------------------------------- #
def chunk_markdown(raw_bytes, max_bytes=256):
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ChunkError("max_bytes must be a positive integer")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ChunkError("Input must be bytes")
    raw = bytes(raw_bytes)
    blocks = parse_blocks(raw)

    chunks = []
    cur = None

    def flush():
        nonlocal cur
        if cur is None:
            return
        bs, be = cur["byte_start"], cur["byte_end"]
        # Single blocks are never split; a block larger than max_bytes is
        # emitted whole rather than hard-truncated (which could also break
        # multi-byte UTF-8 sequences).
        chunks.append({
            "index": len(chunks),
            "heading_path": list(cur["heading_path"]),
            "block_types": list(cur["block_types"]),
            "byte_start": bs,
            "byte_end": be,
            "byte_len": be - bs,
            "tables": list(cur["tables"]),
            "text": raw[bs:be].decode("utf-8"),
        })
        cur = None

    for blk in blocks:
        if blk["type"] == "heading":
            # A heading always starts a fresh chunk and refreshes the path.
            flush()
            cur = {
                "heading_path": list(blk["heading_path"]),
                "block_types": ["heading"],
                "byte_start": blk["byte_start"],
                "byte_end": blk["byte_end"],
                "tables": [],
            }
            continue

        if (cur is not None
                and cur["heading_path"] == blk["heading_path"]
                and blk["byte_end"] - cur["byte_start"] <= max_bytes):
            cur["block_types"].append(blk["type"])
            cur["byte_end"] = blk["byte_end"]
            if blk["type"] == "table":
                cur["tables"].append(blk["table"])
        else:
            flush()
            cur = {
                "heading_path": list(blk["heading_path"]),
                "block_types": [blk["type"]],
                "byte_start": blk["byte_start"],
                "byte_end": blk["byte_end"],
                "tables": [blk["table"]] if blk["type"] == "table" else [],
            }
    flush()

    return {
        "valid": True,
        "total_bytes": len(raw),
        "max_bytes": max_bytes,
        "heading_count": sum(1 for b in blocks if b["type"] == "heading"),
        "block_count": len(blocks),
        "chunk_count": len(chunks),
        "blocks": blocks,
        "chunks": chunks,
    }
