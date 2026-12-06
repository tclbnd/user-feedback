"""Structural Markdown parser for treechunk.

The parser is intentionally zero-dependency and works on Unicode code-point
offsets (``str`` indices).  Every emitted block carries half-open character
spans into the *normalized* document such that ``doc[start_char:end_char]``
is exactly the block text.  UTF-8 byte spans are derived from those same
character spans by the chunker.

Structural guarantees:

* CRLF / CR line endings are normalized to LF first, so all offsets refer to
  the normalized document described by the README contract.
* Fenced code blocks (backtick or tilde, length-aware, CommonMark-ish closing
  rules) are scanned as atomic ranges.  ATX headings and ``#`` comments inside
  a fence are never interpreted as outline nodes.
* ATX headings (levels 1..6, requiring whitespace after the hashes) build a
  multi-level outline stack; every block snapshots its current breadcrumb.
* GFM-style tables (header row + delimiter row) are recognized as atomic
  table blocks spanning header, delimiter and all contiguous pipe rows.
"""

import re


class ChunkSchemaError(ValueError):
    """Raised on invalid chunking case or config schema."""


# ---------------------------------------------------------------------------
# Configuration validation
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "parent_max_chars": 800,
    "child_max_chars": 250,
    "child_overlap_chars": 40,
    "allow_oversize_atomic": True,
}

_INT_CONFIG_KEYS = ("parent_max_chars", "child_max_chars", "child_overlap_chars")


def validate_config(config):
    """Validate a chunk config dict and return a fully populated dict.

    ``bool`` is never accepted as an ``int`` (``True``/``False`` are strictly
    boolean for ``allow_oversize_atomic`` and rejected for the size keys).
    Raises :class:`ChunkSchemaError` on any schema/bounds violation.
    """
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ChunkSchemaError("config must be an object")

    cfg = dict(DEFAULT_CONFIG)
    for key, value in config.items():
        if key not in DEFAULT_CONFIG:
            raise ChunkSchemaError(f"unknown config key: {key!r}")
        if key in _INT_CONFIG_KEYS:
            # bool is a subclass of int -- reject it explicitly.
            if isinstance(value, bool) or not isinstance(value, int):
                raise ChunkSchemaError(f"config {key} must be an integer")
            cfg[key] = value
        elif key == "allow_oversize_atomic":
            if not isinstance(value, bool):
                raise ChunkSchemaError("config allow_oversize_atomic must be a boolean")
            cfg[key] = value

    if cfg["parent_max_chars"] < 1:
        raise ChunkSchemaError("parent_max_chars must be >= 1")
    if cfg["child_max_chars"] < 1:
        raise ChunkSchemaError("child_max_chars must be >= 1")
    if cfg["child_max_chars"] > cfg["parent_max_chars"]:
        raise ChunkSchemaError("child_max_chars must satisfy child_max_chars <= parent_max_chars")
    if cfg["child_overlap_chars"] < 0:
        raise ChunkSchemaError("child_overlap_chars must be >= 0")
    if cfg["child_overlap_chars"] >= cfg["child_max_chars"]:
        raise ChunkSchemaError("child_overlap_chars must satisfy child_overlap_chars < child_max_chars")
    return cfg


# ---------------------------------------------------------------------------
# Normalization and line helpers
# ---------------------------------------------------------------------------

def normalize_markdown(markdown):
    """Normalize CRLF and lone CR to LF."""
    if not isinstance(markdown, str):
        raise ChunkSchemaError("markdown must be a string")
    return markdown.replace("\r\n", "\n").replace("\r", "\n")


_ATX_RE = re.compile(r"^(?P<indent>[ ]{0,3})(?P<hashes>#{1,6})(?P<rest>.*)$")
_FENCE_OPEN_RE = re.compile(r"^(?P<indent>[ ]{0,3})(?P<marker>`{3,}|~{3,})(?P<info>.*)$")
_TABLE_DELIM_RE = re.compile(
    r"^[ ]{0,3}\|?[ ]*:?-{1,}:?[ ]*(?:\|[ ]*:?-{1,}:?[ ]*)*\|?[ ]*$"
)


def _line_parts(doc):
    """Return ``(pieces, starts)`` for ``doc.splitlines(keepends=True)``.

    ``starts[i]`` is the character offset where piece ``i`` begins.  Pieces
    concatenate back to ``doc`` exactly.
    """
    pieces = doc.splitlines(keepends=True)
    starts = []
    pos = 0
    for piece in pieces:
        starts.append(pos)
        pos += len(piece)
    return pieces, starts


def _raw_line(piece):
    """Line content without its trailing line terminator (LF after normalize)."""
    return piece[:-1] if piece.endswith("\n") else piece


def _content_end(start, piece):
    """Offset just past the last content char of a line (at its terminator)."""
    return start + (len(piece) - 1 if piece.endswith("\n") else len(piece))


def _match_atx(raw):
    """Return ``(level, title)`` for an ATX heading line or ``None``.

    Requires whitespace (or end of line) after the opening hash run and strips
    an optional trailing closing hash sequence.
    """
    match = _ATX_RE.match(raw)
    if match is None:
        return None
    rest = match.group("rest")
    # CommonMark: the opening # run must be followed by space/tab or EOL.
    if rest and rest[0] not in (" ", "\t"):
        return None
    level = len(match.group("hashes"))
    core = rest.rstrip(" \t")
    closing = re.match(r"^(.*?)[ \t]+#+[ \t]*$", core)
    if closing is not None:
        title = closing.group(1).strip(" \t")
    else:
        title = core.strip(" \t")
    return level, title


def _match_fence_open(raw):
    """Return ``(fence_char, run_length)`` for an opening fence or ``None``.

    A backtick fence whose info string itself contains backticks is not a valid
    opening fence (CommonMark); tilde fences have no such restriction.
    """
    match = _FENCE_OPEN_RE.match(raw)
    if match is None:
        return None
    marker = match.group("marker")
    fence_char = marker[0]
    run_length = len(marker)
    info = match.group("info")
    if fence_char == "`" and "`" in info:
        return None
    return fence_char, run_length


def _is_fence_close(raw, fence_char, open_run):
    """True if ``raw`` is a closing fence for ``fence_char`` of ``open_run``."""
    pattern = r"^[ ]{0,3}(?P<marker>" + re.escape(fence_char) + r"{3,})[ \t]*$"
    match = re.match(pattern, raw)
    if match is None:
        return False
    return len(match.group("marker")) >= open_run


def _is_table_delimiter(raw):
    return _TABLE_DELIM_RE.match(raw) is not None


# ---------------------------------------------------------------------------
# Document parse
# ---------------------------------------------------------------------------

def _make_block(unit_type, start, end, text, heading_path, section_id):
    return {
        "unit_type": unit_type,
        "start_char": start,
        "end_char": end,
        "text": text,
        "heading_path": list(heading_path),
        "section_id": section_id,
    }


def parse_document(markdown):
    """Parse normalized Markdown into ordered structural blocks.

    Returns ``(doc, blocks)`` where ``doc`` is the LF-normalized document and
    each block is a dict with ``unit_type`` (``paragraph`` / ``code_fence`` /
    ``table``), exact ``start_char``/``end_char`` spans, ``text``
    (``doc[start:end]``), the ``heading_path`` breadcrumb snapshot and a
    monotonic ``section_id`` identifying the heading scope the block belongs
    to (so two headings with identical titles stay distinct sections).
    """
    doc = normalize_markdown(markdown)
    pieces, starts = _line_parts(doc)
    n = len(pieces)

    blocks = []
    outline_stack = []  # list of [level, title]
    section_seq = 0
    current_section = -1  # intro content before the first heading
    paragraph_lines = []

    def breadcrumb():
        return [title for _level, title in outline_stack]

    def flush_paragraph():
        if not paragraph_lines:
            return
        first = paragraph_lines[0]
        last = paragraph_lines[-1]
        start = starts[first]
        end = _content_end(starts[last], pieces[last])
        blocks.append(
            _make_block("paragraph", start, end, doc[start:end], breadcrumb(), current_section)
        )
        paragraph_lines.clear()

    i = 0
    while i < n:
        raw = _raw_line(pieces[i])

        # Blank line: paragraph separator.
        if raw.strip() == "":
            flush_paragraph()
            i += 1
            continue

        # ATX heading (only reachable outside fences because fence scanning
        # jumps over the whole fenced range).
        atx = _match_atx(raw)
        if atx is not None:
            flush_paragraph()
            level, title = atx
            while outline_stack and outline_stack[-1][0] >= level:
                outline_stack.pop()
            outline_stack.append((level, title))
            section_seq += 1
            current_section = section_seq
            i += 1
            continue

        # Fenced code block: find the matching closing fence by length/char.
        fence_open = _match_fence_open(raw)
        if fence_open is not None:
            flush_paragraph()
            fence_char, open_run = fence_open
            close_idx = -1
            j = i + 1
            while j < n:
                if _is_fence_close(_raw_line(pieces[j]), fence_char, open_run):
                    close_idx = j
                    break
                j += 1
            last_idx = close_idx if close_idx != -1 else n - 1
            start = starts[i]
            end = _content_end(starts[last_idx], pieces[last_idx])
            blocks.append(
                _make_block(
                    "code_fence", start, end, doc[start:end], breadcrumb(), current_section
                )
            )
            i = close_idx + 1 if close_idx != -1 else n
            continue

        # GFM table: a pipe-bearing header immediately followed by a delimiter.
        if "|" in raw and i + 1 < n and _is_table_delimiter(_raw_line(pieces[i + 1])):
            flush_paragraph()
            k = i + 2
            while k < n:
                row_raw = _raw_line(pieces[k])
                if row_raw.strip() == "" or "|" not in row_raw:
                    break
                k += 1
            last_idx = k - 1
            start = starts[i]
            end = _content_end(starts[last_idx], pieces[last_idx])
            blocks.append(
                _make_block("table", start, end, doc[start:end], breadcrumb(), current_section)
            )
            i = k
            continue

        # Ordinary paragraph line (consecutive lines are one paragraph block).
        paragraph_lines.append(i)
        i += 1

    flush_paragraph()
    return doc, blocks


def parse_sections(markdown):
    """Compatibility view: group parsed blocks into heading-scope sections.

    Returns ``(doc, sections)`` with each section having
    ``heading_path``, ``start``, ``end`` and ``text`` where the span is the
    contiguous normalized-document range covering all blocks of that heading
    scope (including the blank lines between blocks).
    """
    doc, blocks = parse_document(markdown)
    sections = []
    for block in blocks:
        if not sections or sections[-1]["section_id"] != block["section_id"]:
            sections.append(
                {
                    "heading_path": list(block["heading_path"]),
                    "section_id": block["section_id"],
                    "start": block["start_char"],
                    "end": block["end_char"],
                    "blocks": [],
                }
            )
        sections[-1]["blocks"].append(block)

    result = []
    for section in sections:
        start = section["blocks"][0]["start_char"]
        end = section["blocks"][-1]["end_char"]
        result.append(
            {
                "heading_path": section["heading_path"],
                "start": start,
                "end": end,
                "text": doc[start:end],
            }
        )
    return doc, result

