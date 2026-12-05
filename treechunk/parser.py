"""Structural Markdown parsing for ``treechunk``.

The parser folds CRLF/CR to LF first, then scans the normalized document into
an ordered list of atomic blocks:

* ``code_fence`` -- a fenced code block (backtick or tilde, CommonMark-style
  length-matched closing fence).  Everything inside a fence, including lines
  that look like ATX headings or shorter nested fences, is code content.
* ``table`` -- a GFM-style pipe table (header row followed by a delimiter
  row), consumed row by row as one atomic unit.
* ``paragraph`` -- a maximal run of ordinary consecutive text lines.

ATX headings encountered outside fences maintain a level stack that yields the
multi-level outline and the ``heading_path`` breadcrumb attached to every
following block.  Content before the first heading belongs to the intro
segment with ``heading_path == []``.

All spans are half-open character offsets into the normalized document.
``byte_offsets[k]`` is the UTF-8 byte length of ``doc[:k]``, so character and
byte spans can both recover the exact original text.
"""

import re

__all__ = [
    "ChunkSchemaError",
    "normalize_markdown",
    "utf8_byte_offsets",
    "parse_document",
    "parse_sections",
    "is_table_delimiter",
]


class ChunkSchemaError(ValueError):
    """Raised on invalid chunking case or config schema."""


def normalize_markdown(markdown):
    """Normalize line endings: CRLF and CR become LF."""
    if not isinstance(markdown, str):
        raise ChunkSchemaError("markdown must be a string")
    return markdown.replace("\r\n", "\n").replace("\r", "\n")


def utf8_byte_offsets(doc):
    """Return ``byte_offsets[k] = len(doc[:k].encode('utf-8'))``."""
    offsets = [0]
    total = 0
    for ch in doc:
        total += len(ch.encode("utf-8"))
        offsets.append(total)
    return offsets


# Up to three spaces of indentation are allowed before a fence / ATX heading.
_FENCE_OPEN_RE = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
_ATX_RE = re.compile(r"^(?P<indent> {0,3})(?P<hashes>#{1,6})(?P<tail>(?:[ \t]+.*?)?[ \t]*)$")
_TABLE_CELL_RE = re.compile(r"^\s*:?-{1,}:?\s*$")


def is_table_delimiter(line):
    """Return True for a GFM table separator row (``| --- | :---: |``)."""
    body = line[:-1] if line.endswith("\n") else line
    stripped = body.strip()
    if not stripped or "-" not in stripped:
        return False
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells = stripped.split("|")
    return bool(cells) and all(_TABLE_CELL_RE.match(cell) for cell in cells)


def _parse_atx_title(tail):
    """Extract the heading text from the part after the ``#`` run, removing an
    optional trailing closing hash sequence (``## Title ##`` -> ``Title``)."""
    if not tail:
        return ""
    closing = re.search(r"[ \t]+#+[ \t]*$", tail)
    if closing:
        tail = tail[: closing.start()]
    return tail.strip()


def _make_block(kind, start_char, end_char, doc, byte_offsets, path, segment, **extra):
    text = doc[start_char:end_char]
    block = {
        "kind": kind,
        "start_char": start_char,
        "end_char": end_char,
        "start_byte": byte_offsets[start_char],
        "end_byte": byte_offsets[end_char],
        "text": text,
        "heading_path": list(path),
        "segment": segment,
    }
    block.update(extra)
    return block


def _build_outline(headings):
    """Build a nested outline tree from the flat level/title heading list."""
    root = []
    stack = []  # (level, node)
    for heading in headings:
        node = {
            "level": heading["level"],
            "title": heading["title"],
            "heading_path": list(heading["heading_path"]),
            "start_char": heading["start_char"],
            "end_char": heading["end_char"],
            "children": [],
        }
        while stack and stack[-1][0] >= heading["level"]:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            root.append(node)
        stack.append((heading["level"], node))
    return root


def parse_document(markdown):
    """Parse *markdown* into blocks, headings, segments and an outline tree.

    The returned mapping contains:

    ``doc``
        The normalized document.
    ``byte_offsets``
        Cumulative UTF-8 byte offset for every character boundary.
    ``blocks``
        Ordered block dicts with exact ``start_char/end_char``,
        ``start_byte/end_byte``, ``text``, ``kind`` and ``heading_path``.
    ``headings``
        Flat ATX heading records in document order.
    ``outline``
        Nested multi-level heading tree.
    ``segments``
        Content segments separated by ATX headings; each records its
        ``heading_path`` and the indexes of its blocks.
    """
    doc = normalize_markdown(markdown)
    byte_offsets = utf8_byte_offsets(doc)
    lines = doc.splitlines(keepends=True)
    n_lines = len(lines)
    line_starts = []
    line_offset = 0
    for line in lines:
        line_starts.append(line_offset)
        line_offset += len(line)

    def line_content_end(index):
        raw_line = lines[index]
        return line_starts[index] + len(raw_line) - (1 if raw_line.endswith("\n") else 0)

    blocks = []
    headings = []
    segments = []
    stack = []  # [(level, title)] breadcrumb stack

    def path():
        return [title for _level, title in stack]

    def open_segment():
        segments.append({"heading_path": path(), "block_indexes": []})
        return len(segments) - 1

    # Content before the first heading is the introductory segment [].
    seg_id = open_segment()

    paragraph = None  # {"start": int, "end": int}

    def flush_paragraph():
        nonlocal paragraph
        if paragraph is None:
            return
        block = _make_block(
            "paragraph",
            paragraph["start"],
            paragraph["end"],
            doc,
            byte_offsets,
            path(),
            seg_id,
        )
        blocks.append(block)
        segments[seg_id]["block_indexes"].append(len(blocks) - 1)
        paragraph = None

    i = 0
    while i < n_lines:
        raw = lines[i]
        body = raw[:-1] if raw.endswith("\n") else raw
        line_start = line_starts[i]
        content_end = line_content_end(i)

        # ---- Fenced code block ---------------------------------------
        fence_match = _FENCE_OPEN_RE.match(body)
        fence_valid = False
        if fence_match:
            fence_run = fence_match.group("fence")
            fence_char = fence_run[0]
            fence_len = len(fence_run)
            info = fence_match.group("info")
            # CommonMark: a backtick fence info string cannot contain backticks.
            fence_valid = fence_char == "~" or "`" not in info

        if fence_valid:
            flush_paragraph()
            close_re = re.compile(
                r"^ {0,3}(?P<run>"
                + re.escape(fence_char)
                + r"{"
                + str(fence_len)
                + r",})[ \t]*$"
            )
            end_index = n_lines - 1
            end_char = line_content_end(end_index)
            j = i + 1
            while j < n_lines:
                body_j = lines[j][:-1] if lines[j].endswith("\n") else lines[j]
                if close_re.match(body_j):
                    end_index = j
                    end_char = line_content_end(j)
                    break
                j += 1
            info = fence_match.group("info").strip()
            block = _make_block(
                "code_fence",
                line_start,
                end_char,
                doc,
                byte_offsets,
                path(),
                seg_id,
                fence_char=fence_char,
                fence_len=fence_len,
                lang=info.split()[0] if info else "",
            )
            blocks.append(block)
            segments[seg_id]["block_indexes"].append(len(blocks) - 1)
            i = end_index + 1
            continue

        # ---- ATX heading (only outside fences) -----------------------
        atx_match = _ATX_RE.match(body)
        if atx_match:
            flush_paragraph()
            level = len(atx_match.group("hashes"))
            title = _parse_atx_title(atx_match.group("tail"))
            headings.append(
                {
                    "level": level,
                    "title": title,
                    "start_char": line_start,
                    "end_char": content_end,
                    "heading_path": path(),
                }
            )
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            seg_id = open_segment()
            i += 1
            continue

        # ---- Pipe table (header + delimiter) --------------------------
        if "|" in body and i + 1 < n_lines and is_table_delimiter(lines[i + 1]):
            flush_paragraph()
            end_index = i + 1
            k = i + 2
            while k < n_lines:
                body_k = lines[k][:-1] if lines[k].endswith("\n") else lines[k]
                if body_k.strip() == "":
                    break
                if "|" in body_k or is_table_delimiter(lines[k]):
                    end_index = k
                    k += 1
                else:
                    break
            block = _make_block(
                "table",
                line_start,
                line_content_end(end_index),
                doc,
                byte_offsets,
                path(),
                seg_id,
            )
            blocks.append(block)
            segments[seg_id]["block_indexes"].append(len(blocks) - 1)
            i = end_index + 1
            continue

        # ---- Blank line separates paragraph blocks ---------------------
        if body.strip() == "":
            flush_paragraph()
            i += 1
            continue

        # ---- Ordinary paragraph line (soft wrap keeps one block) ------
        if paragraph is None:
            paragraph = {"start": line_start, "end": content_end}
        paragraph["end"] = content_end
        i += 1

    flush_paragraph()

    return {
        "doc": doc,
        "byte_offsets": byte_offsets,
        "blocks": blocks,
        "headings": headings,
        "outline": _build_outline(headings),
        "segments": segments,
    }


def parse_sections(markdown):
    """Compatibility helper returning ``(normalized_doc, sections)``.

    One section is emitted per content segment between ATX headings (the
    introductory segment has ``heading_path == []``).  Each section exposes
    ``heading_path``, exact ``start``/``end`` character spans, ``text`` (the
    exact normalized slice) and its parsed ``blocks``.
    """
    parsed = parse_document(markdown)
    doc = parsed["doc"]
    sections = []
    for seg in parsed["segments"]:
        indexes = seg["block_indexes"]
        if not indexes:
            continue
        first = parsed["blocks"][indexes[0]]
        last = parsed["blocks"][indexes[-1]]
        start = first["start_char"]
        end = last["end_char"]
        sections.append(
            {
                "heading_path": list(seg["heading_path"]),
                "start": start,
                "end": end,
                "text": doc[start:end],
                "blocks": [parsed["blocks"][idx] for idx in indexes],
            }
        )
    return doc, sections
