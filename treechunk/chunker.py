"""Hierarchical two-level chunker.

Pipeline
--------
1. :func:`treechunk.parser.parse_document` yields fence/table-aware structural
   blocks with breadcrumb paths and exact char spans.
2. Blocks sharing a heading scope are greedily packed into **parent** chunks
   bounded by ``parent_max_chars`` (parents never cross a heading scope).
   A parent's ``text`` is the contiguous normalized-document slice from its
   first block start to its last block end, so its own span always recovers
   the exact text.
3. Each parent produces ordered **children**:
   - ``paragraph`` blocks are split into word-boundary-aligned windows with a
     configurable overlap; every window is an exact slice of the document.
   - ``code_fence`` / ``table`` blocks are atomic: normally they become one
     ``atomic=true`` child.  If such a block exceeds ``child_max_chars`` it is
     emitted whole with ``oversized=true`` when ``allow_oversize_atomic`` is
     true; when that policy is false it is subdivided along physical line /
     table-row boundaries (never through a line or row) into bounded
     non-atomic fragments.
4. Every char span is paired with UTF-8 byte spans derived from the same
   normalized document, and ``doc[start_char:end_char]`` as well as
   ``doc.encode("utf-8")[start_byte:end_byte].decode("utf-8")`` recover the
   exact child/parent text.
"""

from .parser import ChunkSchemaError, parse_document, validate_config


# ---------------------------------------------------------------------------
# Offset helpers
# ---------------------------------------------------------------------------

def utf8_byte_span(doc, start_char, end_char):
    """Return ``(start_byte, end_byte)`` UTF-8 offsets for a char span."""
    start_byte = len(doc[:start_char].encode("utf-8"))
    end_byte = start_byte + len(doc[start_char:end_char].encode("utf-8"))
    return start_byte, end_byte


# ---------------------------------------------------------------------------
# Word-aligned overlapping windows for prose
# ---------------------------------------------------------------------------

def _last_whitespace_before(text, end, start):
    """Index of the rightmost whitespace char in ``text[start:end]`` or None."""
    for idx in range(end - 1, start - 1, -1):
        if text[idx].isspace():
            return idx
    return None


def _word_start_backward(text, pos, lower):
    """Start index of the word containing ``pos``, never below ``lower``."""
    k = pos
    while k > lower and not text[k - 1].isspace():
        k -= 1
    return k


def _trim_interval(text, start, end):
    """Trim surrounding whitespace from ``text[start:end]`` interval."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def word_aligned_windows(text, max_chars, overlap_chars):
    """Split ``text`` into word-boundary-aligned overlapping char intervals.

    Returns a list of ``(rel_start, rel_end)`` half-open intervals into
    ``text``.  Guarantees:

    * every returned window has at most ``max_chars`` characters (unless the
      input itself is shorter);
    * cuts are placed at whitespace word boundaries whenever a boundary exists
      inside the target range; runs with no whitespace (e.g. a long CJK run or
      a giant token) fall back to hard character cuts;
    * consecutive windows overlap by roughly ``overlap_chars``: the next start
      is snapped back to the beginning of the word covering
      ``previous_end - overlap`` so the shared tail/head is word-aligned;
    * intervals always advance (termination is guaranteed even for extreme
      overlap settings).
    """
    n = len(text)
    if n == 0:
        return []
    if n <= max_chars:
        return [_trim_interval(text, 0, n)]

    intervals = []
    start = 0
    while start < n:
        ideal_end = start + max_chars
        end = min(ideal_end, n)

        if end < n:
            # Snap the end cut back to the last word boundary: cutting at the
            # whitespace index leaves the preceding complete word inside.
            ws = _last_whitespace_before(text, end, start)
            if ws is not None and ws >= start + 1:
                end = ws

        win_start, win_end = _trim_interval(text, start, end)
        intervals.append((win_start, win_end))

        if end >= n:
            break

        if overlap_chars <= 0:
            # Adjacent windows; skip the separator run so the next window
            # begins at a word.
            start = end
            while start < n and text[start].isspace():
                start += 1
            continue

        target = end - overlap_chars
        pos = target if target > start else start + 1
        next_start = _word_start_backward(text, pos, start)
        if next_start <= start:
            # Word alignment could not move forward (e.g. one giant token);
            # advance to the current cut and skip any separator.
            next_start = end
            while next_start < n and text[next_start].isspace():
                next_start += 1
        start = next_start

    return intervals


def line_boundary_fragments(text, max_chars):
    """Split an atomic block along physical line boundaries.

    Lines are greedily packed into fragments whose joined length stays within
    ``max_chars`` when possible.  A single line longer than ``max_chars`` is
    emitted on its own (the caller marks it oversized); lines are never cut
    through the middle.  Returns ``(rel_start, rel_end)`` intervals into
    ``text`` (``text`` uses LF between lines and has no trailing newline).
    """
    lines = text.split("\n")
    line_starts = []
    cursor = 0
    for line in lines:
        line_starts.append(cursor)
        cursor += len(line) + 1  # +1 for the '\n' between lines

    fragments = []
    first = 0
    for idx in range(len(lines)):
        fragment_len = line_starts[idx] + len(lines[idx]) - line_starts[first]
        if fragment_len > max_chars and idx > first:
            prev_end = line_starts[idx - 1] + len(lines[idx - 1])
            fragments.append((line_starts[first], prev_end))
            first = idx
    last_end = line_starts[-1] + len(lines[-1])
    fragments.append((line_starts[first], last_end))
    return fragments


def word_aligned_segments(text, max_chars):
    """Disjoint word-boundary-aligned segments for parent chunks.

    Unlike :func:`word_aligned_windows`, segments carry no overlap: parent
    chunks are non-overlapping context units.  Cuts snap to whitespace word
    boundaries; whitespace-free runs fall back to hard cuts.  Returned
    intervals are trimmed to non-whitespace content edges.
    """
    n = len(text)
    if n == 0:
        return []
    if n <= max_chars:
        return [(0, n)]

    segments = []
    start = 0
    while start < n:
        end = min(start + max_chars, n)
        if end < n:
            ws = _last_whitespace_before(text, end, start)
            if ws is not None and ws >= start + 1:
                end = ws
        seg_start, seg_end = _trim_interval(text, start, end)
        segments.append((seg_start, seg_end))
        if end >= n:
            break
        start = end
        while start < n and text[start].isspace():
            start += 1
    return segments


# ---------------------------------------------------------------------------
# Document chunking
# ---------------------------------------------------------------------------

def _build_child(cid, parent_id, heading_path, unit_type, atomic, oversized,
                 doc, start_char, end_char):
    text = doc[start_char:end_char]
    start_byte, end_byte = utf8_byte_span(doc, start_char, end_char)
    return {
        "id": cid,
        "parent_id": parent_id,
        "heading_path": list(heading_path),
        "unit_type": unit_type,
        "atomic": bool(atomic),
        "oversized": bool(oversized),
        "start_char": start_char,
        "end_char": end_char,
        "start_byte": start_byte,
        "end_byte": end_byte,
        "text": text,
    }


def chunk_document(markdown, config=None):
    """Chunk normalized Markdown into hierarchical parents and children.

    See the module docstring and ``README.md`` for the output contract.
    """
    cfg = validate_config(config)
    parent_max = cfg["parent_max_chars"]
    child_max = cfg["child_max_chars"]
    overlap = cfg["child_overlap_chars"]
    allow_oversize_atomic = cfg["allow_oversize_atomic"]

    doc, blocks = parse_document(markdown)

    # Group blocks by heading scope (section_id changes at every heading,
    # so repeated identical titles remain distinct sections).
    groups = []
    for block in blocks:
        if not groups or groups[-1]["section_id"] != block["section_id"]:
            groups.append(
                {
                    "heading_path": list(block["heading_path"]),
                    "section_id": block["section_id"],
                    "blocks": [],
                }
            )
        groups[-1]["blocks"].append(block)

    parents = []
    children = []
    parent_no = 0
    child_no = 0

    for group in groups:
        # Turn blocks into parent-sized *candidates*.  Atomic blocks
        # (fences/tables) are indivisible candidates; an over-long prose
        # block is first segmented at word boundaries so no parent exceeds
        # parent_max unless it contains an unbreakable token.
        candidates = []
        for block in group["blocks"]:
            path = block["heading_path"]
            if block["unit_type"] == "paragraph" and len(block["text"]) > parent_max:
                for rel_start, rel_end in word_aligned_segments(
                    block["text"], parent_max
                ):
                    candidates.append(
                        {
                            "unit_type": "paragraph",
                            "heading_path": list(path),
                            "start_char": block["start_char"] + rel_start,
                            "end_char": block["start_char"] + rel_end,
                            "text": block["text"][rel_start:rel_end],
                        }
                    )
            else:
                candidates.append(
                    {
                        "unit_type": block["unit_type"],
                        "heading_path": list(path),
                        "start_char": block["start_char"],
                        "end_char": block["end_char"],
                        "text": block["text"],
                    }
                )

        # Greedy packing of candidates into parents within the section.  The
        # parent span is the contiguous slice from its first candidate start
        # to its last candidate end (inter-block blank lines included).
        buckets = []
        current = []
        for candidate in candidates:
            if not current:
                current.append(candidate)
            elif candidate["end_char"] - current[0]["start_char"] <= parent_max:
                current.append(candidate)
            else:
                buckets.append(current)
                current = [candidate]
        if current:
            buckets.append(current)

        for bucket in buckets:
            parent_id = f"p{parent_no}"
            parent_no += 1

            parent_start = bucket[0]["start_char"]
            parent_end = bucket[-1]["end_char"]
            parent_text = doc[parent_start:parent_end]
            parent_start_byte, parent_end_byte = utf8_byte_span(
                doc, parent_start, parent_end
            )

            child_ids = []
            for candidate in bucket:
                path = candidate["heading_path"]
                cand_start = candidate["start_char"]
                cand_end = candidate["end_char"]
                cand_text = candidate["text"]
                cand_len = cand_end - cand_start

                if candidate["unit_type"] == "paragraph":
                    for rel_start, rel_end in word_aligned_windows(
                        cand_text, child_max, overlap
                    ):
                        cs = cand_start + rel_start
                        ce = cand_start + rel_end
                        child = _build_child(
                            f"c{child_no}", parent_id, path, "paragraph",
                            False, (ce - cs) > child_max,
                            doc, cs, ce,
                        )
                        child_no += 1
                        children.append(child)
                        child_ids.append(child["id"])
                    continue

                unit_type = candidate["unit_type"]  # "code_fence" or "table"

                if cand_len <= child_max or allow_oversize_atomic:
                    # Atomic protection: keep the whole fence/table as one
                    # child.  Oversized atoms are flagged but preserved when
                    # the policy allows them.
                    child = _build_child(
                        f"c{child_no}", parent_id, path, unit_type,
                        True, cand_len > child_max,
                        doc, cand_start, cand_end,
                    )
                    child_no += 1
                    children.append(child)
                    child_ids.append(child["id"])
                else:
                    # Oversize atomic block with the strict policy: enforce
                    # the child budget by splitting at line/row boundaries.
                    for rel_start, rel_end in line_boundary_fragments(
                        cand_text, child_max
                    ):
                        cs = cand_start + rel_start
                        ce = cand_start + rel_end
                        fragment_len = ce - cs
                        child = _build_child(
                            f"c{child_no}", parent_id, path, unit_type,
                            False, fragment_len > child_max,
                            doc, cs, ce,
                        )
                        child_no += 1
                        children.append(child)
                        child_ids.append(child["id"])

            parents.append(
                {
                    "id": parent_id,
                    "heading_path": list(group["heading_path"]),
                    "start_char": parent_start,
                    "end_char": parent_end,
                    "start_byte": parent_start_byte,
                    "end_byte": parent_end_byte,
                    "text": parent_text,
                    "child_ids": child_ids,
                }
            )

    return {
        "doc_chars": len(doc),
        "doc_bytes": len(doc.encode("utf-8")),
        "parents": parents,
        "children": children,
    }


# ---------------------------------------------------------------------------
# Case evaluation (CLI entry point)
# ---------------------------------------------------------------------------

def evaluate_case(case, default_name="case"):
    """Validate and evaluate one case object; always return a report dict."""
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name"):
        name = case["name"]
    else:
        name = default_name

    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise ChunkSchemaError("case must be an object with an operations list")

        results = []
        for op in case["operations"]:
            if not isinstance(op, dict) or op.get("op") != "chunk":
                raise ChunkSchemaError("unsupported operation")
            if "markdown" not in op or not isinstance(op.get("markdown"), str):
                raise ChunkSchemaError("chunk operation requires a string 'markdown' field")
            if "config" in op and op.get("config") is not None and not isinstance(op.get("config"), dict):
                raise ChunkSchemaError("config must be an object")
            result = chunk_document(op["markdown"], op.get("config"))
            results.append({"op": "chunk", **result})

        return {"name": name, "valid": True, "error": None, "results": results}
    except ChunkSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

