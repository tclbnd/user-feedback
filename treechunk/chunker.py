"""Two-level hierarchical chunking for ``treechunk``.

Pipeline
--------
1. :func:`treechunk.parser.parse_document` recognizes fences, tables, ATX
   headings and the breadcrumb outline with exact offsets.
2. Blocks are greedily packed into **parent** chunks inside each heading
   segment, never crossing a section boundary and never cutting a structural
   block at parent level.
3. Each parent is turned into ordered **children**:
   * paragraph text is split into ``child_max_chars`` windows with
     ``child_overlap_chars`` characters of overlap, with boundaries snapped to
     whole-word edges (over-long unbreakable tokens are hard-cut);
   * ``code_fence`` / ``table`` blocks are atomic: normally one child keeping
     the whole block and its ``unit_type``; when such a block exceeds
     ``child_max_chars`` it is either kept whole with ``oversized=True``
     (``allow_oversize_atomic=True``) or tiled into bounded line-aware
     fragments (``allow_oversize_atomic=False``).

Every emitted span is a half-open character range whose UTF-8 byte range
recovers the same text from the normalized document.
"""

import re

from .parser import ChunkSchemaError, parse_document

DEFAULT_CONFIG = {
    "parent_max_chars": 800,
    "child_max_chars": 250,
    "child_overlap_chars": 40,
    "allow_oversize_atomic": True,
}
_INT_FIELDS = ("parent_max_chars", "child_max_chars", "child_overlap_chars")

_WORD_RE = re.compile(r"\S+")


def validate_config(config):
    """Validate and merge *config* over :data:`DEFAULT_CONFIG`.

    ``bool`` is never accepted as an ``int`` and unknown keys are rejected.
    Returns a plain dict with all four effective fields.
    """
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise ChunkSchemaError("config must be an object")

    cfg = dict(DEFAULT_CONFIG)
    for key, value in config.items():
        if key not in DEFAULT_CONFIG:
            raise ChunkSchemaError(f"unknown config key: {key!r}")
        if key in _INT_FIELDS:
            # bool is a subclass of int -- reject it explicitly.
            if isinstance(value, bool) or not isinstance(value, int):
                raise ChunkSchemaError(f"config {key} must be an integer")
            if key == "child_overlap_chars":
                if value < 0:
                    raise ChunkSchemaError("config child_overlap_chars must be >= 0")
            elif value < 1:
                raise ChunkSchemaError(f"config {key} must be >= 1")
            cfg[key] = value
        else:
            if not isinstance(value, bool):
                raise ChunkSchemaError(f"config {key} must be a boolean")
            cfg[key] = value

    if cfg["child_max_chars"] > cfg["parent_max_chars"]:
        raise ChunkSchemaError("config child_max_chars must be <= parent_max_chars")
    if cfg["child_overlap_chars"] >= cfg["child_max_chars"]:
        raise ChunkSchemaError("config child_overlap_chars must be < child_max_chars")
    return cfg


def word_aligned_windows(text, max_len, overlap):
    """Split *text* into overlapping, word-aligned character ranges.

    Returns a list of ``(start, end)`` half-open ranges into *text*.  Whole
    whitespace-delimited words are packed so cut positions never land inside a
    word; consecutive windows re-include a suffix of whole words whose length
    is as close as possible to *overlap*.  A single word longer than
    *max_len* is hard-cut into bounded pieces.  Every returned range has
    length at most *max_len* and iteration always makes forward progress.
    """
    n = len(text)
    if n == 0:
        return []
    if n <= max_len:
        return [(0, n)]

    words = [(match.start(), match.end()) for match in _WORD_RE.finditer(text)]
    ranges = []
    wi = 0
    n_words = len(words)

    while wi < n_words:
        first_start = words[wi][0]

        # Pack whole words while the span from the first word fits.
        wj = wi
        while wj < n_words and words[wj][1] - first_start <= max_len:
            wj += 1

        if wj == wi:
            # The first word itself is longer than max_len: hard-cut it.
            word_start, word_end = words[wi]
            cut = word_start
            while cut < word_end:
                end = min(cut + max_len, word_end)
                ranges.append((cut, end))
                cut = end
            wi += 1
            continue

        last = wj - 1
        end = words[last][1]
        ranges.append((first_start, end))

        if wj == n_words:
            break

        # Rewind the next window's first word so the duplicated whole-word
        # suffix is closest to the requested overlap in characters.
        target = end - overlap
        best_k = wi
        best_distance = None
        for k in range(wi, last + 1):
            distance = abs(words[k][0] - target)
            if (
                best_distance is None
                or distance < best_distance
                or (distance == best_distance and k > best_k)
            ):
                best_distance = distance
                best_k = k

        # Progress guard: starting at best_k must reach a word beyond `last`.
        probe = best_k
        probe_start = words[best_k][0]
        while probe < n_words and words[probe][1] - probe_start <= max_len:
            probe += 1
        if probe - 1 <= last:
            best_k = last + 1
        wi = best_k

    return ranges


def split_atomic_overflow(text, max_len):
    """Tile an over-long atomic block into bounded ranges.

    Cuts preferentially happen right after a line break (so code/table rows
    stay intact where possible); an over-long line is hard-cut at *max_len*.
    The returned ranges are contiguous and partition *text* exactly, each no
    longer than *max_len*.
    """
    n = len(text)
    ranges = []
    start = 0
    while start < n:
        ideal = min(start + max_len, n)
        if ideal == n:
            ranges.append((start, n))
            break
        newline = text.rfind("\n", start, ideal)
        if newline >= start:
            end = newline + 1  # keep the line terminator with the piece
        else:
            end = ideal
        ranges.append((start, end))
        start = end
    return ranges


def _make_child(unit_type, path, start_char, end_char, text, atomic, oversized, byte_offsets):
    return {
        "unit_type": unit_type,
        "heading_path": list(path),
        "atomic": atomic,
        "oversized": oversized,
        "start_char": start_char,
        "end_char": end_char,
        "start_byte": byte_offsets[start_char],
        "end_byte": byte_offsets[end_char],
        "text": text,
    }


def _build_children(block, cfg, byte_offsets):
    """Build the ordered child records (without id/parent_id) for one block."""
    kind = block["kind"]
    path = block["heading_path"]
    base = block["start_char"]
    text = block["text"]
    max_chars = cfg["child_max_chars"]
    overlap = cfg["child_overlap_chars"]

    if kind == "paragraph":
        children = []
        for local_start, local_end in word_aligned_windows(text, max_chars, overlap):
            start_char = base + local_start
            end_char = base + local_end
            piece = text[local_start:local_end]
            children.append(
                _make_child(
                    "paragraph",
                    path,
                    start_char,
                    end_char,
                    piece,
                    False,
                    local_end - local_start > max_chars,
                    byte_offsets,
                )
            )
        return children

    # Atomic structural block: fenced code or pipe table.
    if len(text) <= max_chars:
        ranges = [(0, len(text))]
        atomic = True
        oversized = False
    elif cfg["allow_oversize_atomic"]:
        # Atomic protection wins: keep the whole block and flag it oversize.
        ranges = [(0, len(text))]
        atomic = True
        oversized = True
    else:
        # Over-limit strategy: the caller forbids oversize atoms, so tile the
        # block into line-aware bounded fragments that retain their type.
        ranges = split_atomic_overflow(text, max_chars)
        atomic = False
        oversized = False

    children = []
    for local_start, local_end in ranges:
        start_char = base + local_start
        end_char = base + local_end
        piece = text[local_start:local_end]
        children.append(
            _make_child(
                kind,
                path,
                start_char,
                end_char,
                piece,
                atomic,
                oversized and (local_end - local_start > max_chars),
                byte_offsets,
            )
        )
    return children


def chunk_document(markdown, config=None):
    """Chunk *markdown* into the two-level parent/child report mapping.

    See the repository README for the full output contract.  Raises
    :class:`ChunkSchemaError` for non-string markdown or invalid config.
    """
    cfg = validate_config(config)
    parsed = parse_document(markdown)
    doc = parsed["doc"]
    byte_offsets = parsed["byte_offsets"]
    blocks = parsed["blocks"]

    parents = []
    children = []
    parent_seq = 0
    child_seq = 0

    for segment in parsed["segments"]:
        segment_blocks = [blocks[index] for index in segment["block_indexes"]]
        if not segment_blocks:
            continue

        # Greedy structural packing: a parent spans a contiguous run of whole
        # blocks inside one section and stays within parent_max_chars when a
        # single block allows it.
        groups = []
        current = []
        for block in segment_blocks:
            if not current:
                current = [block]
                continue
            candidate_end = block["end_char"]
            if candidate_end - current[0]["start_char"] <= cfg["parent_max_chars"]:
                current.append(block)
            else:
                groups.append(current)
                current = [block]
        if current:
            groups.append(current)

        for group in groups:
            parent_id = f"p{parent_seq}"
            parent_seq += 1
            parent_start = group[0]["start_char"]
            parent_end = group[-1]["end_char"]
            path = list(group[0]["heading_path"])

            child_ids = []
            for block in group:
                for child_body in _build_children(block, cfg, byte_offsets):
                    child_id = f"c{child_seq}"
                    child_seq += 1
                    child = {"id": child_id, "parent_id": parent_id}
                    child.update(child_body)
                    child_ids.append(child_id)
                    children.append(child)

            parents.append(
                {
                    "id": parent_id,
                    "heading_path": path,
                    "start_char": parent_start,
                    "end_char": parent_end,
                    "start_byte": byte_offsets[parent_start],
                    "end_byte": byte_offsets[parent_end],
                    "text": doc[parent_start:parent_end],
                    "child_ids": child_ids,
                }
            )

    return {
        "doc_chars": len(doc),
        "doc_bytes": byte_offsets[len(doc)],
        "parents": parents,
        "children": children,
    }


def evaluate_case(case, default_name="case"):
    """Validate and evaluate one CLI case object; always return a report dict."""
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name"):
        name = case["name"]
    else:
        name = default_name

    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise ChunkSchemaError("case must be an object with operations list")

        results = []
        for operation in case["operations"]:
            if not isinstance(operation, dict) or operation.get("op") != "chunk":
                raise ChunkSchemaError("unsupported operation")
            result = chunk_document(
                operation.get("markdown"), operation.get("config")
            )
            results.append({"op": "chunk", **result})

        return {"name": name, "valid": True, "error": None, "results": results}
    except ChunkSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
