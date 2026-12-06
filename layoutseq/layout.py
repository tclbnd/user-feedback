"""Document layout reading order and cross-page merge processor.

Implements the layoutseq specification from README.md:

* strict schema validation for cases, pages, blocks, bboxes, tables and config;
* running header/footer filtering;
* full-width band segmentation plus strict horizontal-projection column
  clustering for reading-order reconstruction (column-major within bands);
* cross-page continuation merging for unfinished paragraphs (hyphen-aware
  de-word-breaking plus CJK/Latin aware joining) and equal-column-count
  tables (repeated continuation header removal, newline joined table text).
"""
from __future__ import annotations

import math
import re
from typing import Any

BLOCK_TYPES = (
    "header",
    "footer",
    "title",
    "paragraph",
    "table",
    "caption",
    "figure",
)

_HEADER_FOOTER_TYPES = ("header", "footer")

DEFAULT_CONFIG: dict[str, Any] = {
    "drop_running_headers_footers": True,
    "full_width_ratio": 0.6,
}

# Characters that count as sentence-final punctuation when deciding whether a
# page-tail paragraph is still unfinished and should continue on the next page.
_SENTENCE_TERMINATORS = frozenset("。！？!?．.…")
# Closing brackets/quotes that may trail a sentence terminator.
_CLOSING_PUNCT = frozenset("”’\"')）】》〉]}》")
# Hyphen-like characters used for an end-of-line broken English word.
_BREAK_HYPHENS = "-‐‑"
_HYPHEN_BREAK_RE = re.compile(r"[" + re.escape(_BREAK_HYPHENS) + r"][ \t]*$")

_CJK_RANGES = (
    (0x2E80, 0x2EFF),   # CJK radicals
    (0x3000, 0x303F),   # CJK symbols and punctuation
    (0x3400, 0x4DBF),   # CJK Ext A
    (0x4E00, 0x9FFF),   # CJK unified ideographs
    (0xF900, 0xFAFF),   # CJK compatibility ideographs
    (0xFF00, 0xFFEF),   # halfwidth/fullwidth forms
)


class LayoutSchemaError(ValueError):
    """Raised when page, bbox, block, table or config schema is invalid."""


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _is_real_number(value: Any) -> bool:
    """True for int/float (excluding bool) that is finite."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_cjk_char(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _CJK_RANGES)


def _sort_key(block: dict[str, Any]) -> tuple[float, float, str]:
    x0, y0, _x1, _y1 = block["bbox"]
    return (y0, x0, block["id"])


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and normalize a process config."""
    if config is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(config, dict):
        raise LayoutSchemaError("config must be an object")
    unknown = set(config) - set(DEFAULT_CONFIG)
    if unknown:
        raise LayoutSchemaError(
            "unknown config key(s): " + ", ".join(sorted(unknown))
        )
    drop = config.get(
        "drop_running_headers_footers",
        DEFAULT_CONFIG["drop_running_headers_footers"],
    )
    if not isinstance(drop, bool):
        raise LayoutSchemaError(
            "config.drop_running_headers_footers must be a boolean"
        )
    ratio = config.get("full_width_ratio", DEFAULT_CONFIG["full_width_ratio"])
    if not _is_real_number(ratio) or not (0.0 < ratio <= 1.0):
        raise LayoutSchemaError(
            "config.full_width_ratio must be a finite number in (0, 1]"
        )
    return {"drop_running_headers_footers": drop, "full_width_ratio": ratio}


def _validate_rows(rows: Any, block_id: str) -> list[list[str]]:
    if not isinstance(rows, list) or not rows:
        raise LayoutSchemaError(
            f"block {block_id!r}: table rows must be a non-empty 2D list"
        )
    width = None
    normalized: list[list[str]] = []
    for r_idx, row in enumerate(rows):
        if not isinstance(row, list) or not row:
            raise LayoutSchemaError(
                f"block {block_id!r}: table row {r_idx} must be a non-empty list"
            )
        if width is None:
            width = len(row)
        elif len(row) != width:
            raise LayoutSchemaError(
                f"block {block_id!r}: table rows must be rectangular "
                f"(expected {width} columns, row {r_idx} has {len(row)})"
            )
        for c_idx, cell in enumerate(row):
            if not isinstance(cell, str):
                raise LayoutSchemaError(
                    f"block {block_id!r}: table cell at row {r_idx}, "
                    f"col {c_idx} must be a string"
                )
        normalized.append(list(row))
    return normalized


def _validate_block(
    block: Any,
    page_width: float,
    page_height: float,
    seen_ids: set[str],
) -> dict[str, Any]:
    if not isinstance(block, dict):
        raise LayoutSchemaError("each block must be an object")

    block_id = block.get("id")
    if not isinstance(block_id, str) or not block_id:
        raise LayoutSchemaError("block id must be a non-empty string")
    if any(ch.isspace() for ch in block_id):
        raise LayoutSchemaError(f"block id {block_id!r} must not contain whitespace")
    if block_id in seen_ids:
        raise LayoutSchemaError(f"duplicate block id: {block_id!r}")
    seen_ids.add(block_id)

    block_type = block.get("type")
    if block_type not in BLOCK_TYPES:
        raise LayoutSchemaError(
            f"block {block_id!r}: invalid type {block_type!r}; "
            f"expected one of {', '.join(BLOCK_TYPES)}"
        )

    bbox = block.get("bbox")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise LayoutSchemaError(
            f"block {block_id!r}: bbox must be four numbers [x0, y0, x1, y1]"
        )
    if not all(_is_real_number(v) for v in bbox):
        raise LayoutSchemaError(
            f"block {block_id!r}: bbox coordinates must be finite numbers "
            "(booleans are not accepted)"
        )
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if x0 >= x1 or y0 >= y1:
        raise LayoutSchemaError(
            f"block {block_id!r}: bbox width and height must be positive"
        )
    if x0 < 0.0 or y0 < 0.0 or x1 > page_width or y1 > page_height:
        raise LayoutSchemaError(
            f"block {block_id!r}: bbox {list(bbox)} lies outside page "
            f"({page_width}, {page_height})"
        )

    if "text" in block and block.get("text") is not None and not isinstance(
        block.get("text"), str
    ):
        raise LayoutSchemaError(f"block {block_id!r}: text must be a string")

    if "has_header_row" in block:
        header_flag = block["has_header_row"]
        if not isinstance(header_flag, bool):
            raise LayoutSchemaError(
                f"block {block_id!r}: has_header_row must be a boolean"
            )
        if header_flag and block_type != "table":
            raise LayoutSchemaError(
                f"block {block_id!r}: has_header_row=true is only allowed "
                "for table blocks"
            )

    if "rows" in block and block["rows"] is not None:
        if block_type != "table":
            raise LayoutSchemaError(
                f"block {block_id!r}: rows are only allowed on table blocks"
            )
        _validate_rows(block["rows"], block_id)

    return block


def validate_page(page: Any, seen_ids: set[str] | None = None) -> dict[str, Any]:
    """Validate one page object (and its blocks).

    When ``seen_ids`` is supplied, block ids are checked for global uniqueness
    across pages; otherwise uniqueness is enforced within this page.
    """
    if not isinstance(page, dict):
        raise LayoutSchemaError("each page must be an object")

    page_num = page.get("page")
    if not isinstance(page_num, int) or isinstance(page_num, bool) or page_num <= 0:
        raise LayoutSchemaError("page.page must be a positive integer")

    width = page.get("width")
    height = page.get("height")
    if not _is_real_number(width) or width <= 0:
        raise LayoutSchemaError("page.width must be a finite positive number")
    if not _is_real_number(height) or height <= 0:
        raise LayoutSchemaError("page.height must be a finite positive number")
    width = float(width)
    height = float(height)

    blocks = page.get("blocks", [])
    if blocks is None:
        blocks = []
    if not isinstance(blocks, list):
        raise LayoutSchemaError("page.blocks must be a list")

    if seen_ids is None:
        seen_ids = set()
    for block in blocks:
        _validate_block(block, width, height, seen_ids)

    return page


def _validate_pages(pages: Any, seen_ids: set[str] | None = None) -> list[dict[str, Any]]:
    if not isinstance(pages, list) or not pages:
        raise LayoutSchemaError("pages must be a non-empty list")
    if seen_ids is None:
        seen_ids = set()
    validated: list[dict[str, Any]] = []
    previous_page: int | None = None
    for page in pages:
        vp = validate_page(page, seen_ids)
        page_num = vp["page"]
        if previous_page is not None and page_num <= previous_page:
            raise LayoutSchemaError(
                "page numbers must be strictly increasing: "
                f"{previous_page} then {page_num}"
            )
        previous_page = page_num
        validated.append(vp)
    return validated


# ---------------------------------------------------------------------------
# Reading order: band segmentation + projection column clustering
# ---------------------------------------------------------------------------

def _strict_x_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when the x projections overlap with positive length (touching
    edges at a single coordinate does not count as strict overlap)."""
    a0, _ay0, a1, _ay1 = a["bbox"]
    b0, _by0, b1, _by1 = b["bbox"]
    return max(a0, b0) < min(a1, b1)


def _order_band(band: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order blocks inside one horizontal band.

    Blocks are split into columns via connected components of the strict
    horizontal-projection overlap graph; columns are ordered left-to-right
    by their left edge and blocks inside a column by (y0, x0, id).
    """
    if len(band) <= 1:
        return list(band)

    n = len(band)
    parent = list(range(n))

    def find(i: int) -> int:
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != i:
            parent[i], i = root, parent[i]
        return root

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i in range(n):
        for j in range(i + 1, n):
            if _strict_x_overlap(band[i], band[j]):
                union(i, j)

    columns: dict[int, list[dict[str, Any]]] = {}
    for i, block in enumerate(band):
        columns.setdefault(find(i), []).append(block)

    ordered_columns = sorted(
        columns.values(),
        key=lambda col: min(b["bbox"][0] for b in col),
    )
    ordered: list[dict[str, Any]] = []
    for column in ordered_columns:
        ordered.extend(sorted(column, key=_sort_key))
    return ordered


def _order_retained_blocks(
    blocks: list[dict[str, Any]],
    page_width: float,
    full_width_ratio: float,
) -> list[dict[str, Any]]:
    """Build the reading order for retained (non-header/footer) blocks."""
    if not blocks:
        return []

    full_width_ids = {
        b["id"]
        for b in blocks
        if (b["bbox"][2] - b["bbox"][0]) / page_width >= full_width_ratio
    }

    # Sweep in the canonical (y0, x0, id) order.  A full-width block closes
    # the current columnar gap band and occupies its own horizontal strip;
    # non-full-width blocks accumulate into the gap band between two
    # full-width strips (or before the first / after the last one).
    bands: list[list[dict[str, Any]]] = []
    gap_band: list[dict[str, Any]] = []
    for block in sorted(blocks, key=_sort_key):
        if block["id"] in full_width_ids:
            if gap_band:
                bands.append(gap_band)
                gap_band = []
            bands.append([block])
        else:
            gap_band.append(block)
    if gap_band:
        bands.append(gap_band)

    ordered: list[dict[str, Any]] = []
    for band in bands:
        ordered.extend(_order_band(band))
    return ordered


def order_page_blocks(
    page_obj: dict[str, Any], config: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate one page, filter running headers/footers and return the
    retained blocks in reading order together with the dropped block ids
    (ordered by (y0, x0, id)).
    """
    cfg = validate_config(config)
    page = validate_page(page_obj)
    blocks = page.get("blocks", [])

    dropped: list[dict[str, Any]] = []
    retained: list[dict[str, Any]] = []
    for block in blocks:
        if cfg["drop_running_headers_footers"] and block["type"] in _HEADER_FOOTER_TYPES:
            dropped.append(block)
        else:
            retained.append(block)

    dropped_ids = [b["id"] for b in sorted(dropped, key=_sort_key)]
    ordered = _order_retained_blocks(
        retained, float(page["width"]), cfg["full_width_ratio"]
    )
    return ordered, dropped_ids


# ---------------------------------------------------------------------------
# Cross-page continuation
# ---------------------------------------------------------------------------

def _paragraph_is_unfinished(text: str) -> bool:
    """Heuristic for a page-tail paragraph that is broken across a page."""
    if not isinstance(text, str) or not text.strip():
        return False
    tail = text.rstrip()
    # Ignore closing quotes/brackets wrapping the final sentence.
    while tail and tail[-1] in _CLOSING_PUNCT:
        tail = tail[:-1].rstrip()
    if not tail:
        return False
    return tail[-1] not in _SENTENCE_TERMINATORS


def _join_paragraph_text(left: str, right: str) -> str:
    """Join two parts of a split paragraph.

    * A trailing hyphen (ASCII/Unicode hyphen) on the left is treated as an
      end-of-line word break and removed before direct concatenation
      (``"token-" + "ization" -> "tokenization"``; internal hyphens kept).
    * When the junction touches CJK characters no space is inserted.
    * Otherwise the two Latin-ish fragments are joined with a single space,
      unless either side already carries boundary whitespace.
    """
    match = _HYPHEN_BREAK_RE.search(left)
    if match is not None:
        return left[: match.start()] + right.lstrip()

    left_stripped = left.rstrip()
    right_stripped = right.lstrip()
    left_edge = left_stripped[-1] if left_stripped else ""
    right_edge = right_stripped[0] if right_stripped else ""

    if left != left.rstrip() or right != right.lstrip():
        separator = ""
    elif _is_cjk_char(left_edge) or _is_cjk_char(right_edge):
        separator = ""
    else:
        separator = " "
    return left + separator + right


def _make_block(unit: dict[str, Any], page_num: int) -> dict[str, Any]:
    rows = unit.get("rows")
    return {
        "id": unit["id"],
        "source_ids": [unit["id"]],
        "pages": [page_num],
        "type": unit["type"],
        "text": unit.get("text", "") or "",
        "rows": [list(row) for row in rows] if rows is not None else None,
        "has_header_row": bool(unit.get("has_header_row", False)),
        "deduped_headers": 0,
    }


def _can_continue(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left["type"] == "paragraph" and right["type"] == "paragraph":
        return bool(right.get("text", "").strip()) and _paragraph_is_unfinished(
            left.get("text", "")
        )
    if left["type"] == "table" and right["type"] == "table":
        left_rows = left.get("rows")
        right_rows = right.get("rows")
        if not left_rows or not right_rows:
            return False
        return len(left_rows[0]) == len(right_rows[0])
    return False


def _merge_units(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Merge a page-tail merged block with the next page's head block."""
    merged: dict[str, Any] = {
        "id": left["id"],
        "source_ids": list(left["source_ids"]) + list(right["source_ids"]),
        "pages": sorted(set(left["pages"] + right["pages"])),
        "type": left["type"],
        "text": "",
        "rows": None,
        "has_header_row": bool(left.get("has_header_row", False))
        or bool(right.get("has_header_row", False)),
        "deduped_headers": int(left.get("deduped_headers", 0)),
    }

    if left["type"] == "paragraph":
        merged["text"] = _join_paragraph_text(left.get("text", ""), right.get("text", ""))
        return merged

    # Table continuation: equal column counts were checked by _can_continue.
    rows = [list(row) for row in (left.get("rows") or [])]
    right_rows = right.get("rows") or []
    added = right_rows
    if right.get("has_header_row") and right_rows:
        # The continuation page repeats the header row; drop it and count it.
        added = right_rows[1:]
        merged["deduped_headers"] += 1
    rows.extend(list(row) for row in added)
    merged["rows"] = rows

    text_parts = [
        text
        for text in (left.get("text", ""), right.get("text", ""))
        if isinstance(text, str) and text
    ]
    merged["text"] = "\n".join(text_parts)
    return merged


def process_document(pages: list[dict[str, Any]], config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reorder every page and stitch cross-page paragraph/table continuations."""
    cfg = validate_config(config)
    validated_pages = _validate_pages(pages)

    page_entries: list[tuple[int, list[dict[str, Any]]]] = []
    dropped_ids: list[str] = []
    page_orders: dict[str, list[str]] = {}

    for page in validated_pages:
        ordered, dropped = order_page_blocks(page, cfg)
        page_num = page["page"]
        page_entries.append((page_num, ordered))
        dropped_ids.extend(dropped)
        page_orders[str(page_num)] = [block["id"] for block in ordered]

    merged_blocks: list[dict[str, Any]] = []
    for i, (page_num, ordered_blocks) in enumerate(page_entries):
        units = [_make_block(block, page_num) for block in ordered_blocks]

        # A stitch is only attempted at the retained-block boundary of two
        # adjacent entries in the page list: previous page tail vs current
        # page head.  An empty retained page breaks the boundary chain.
        if i == 0 or not page_entries[i - 1][1] or not units:
            merged_blocks.extend(units)
            continue

        tail = merged_blocks[-1]
        head = units[0]
        if _can_continue(tail, head):
            merged_blocks[-1] = _merge_units(tail, head)
            merged_blocks.extend(units[1:])
        else:
            merged_blocks.extend(units)

    return {
        "op": "process",
        "dropped_ids": dropped_ids,
        "page_orders": page_orders,
        "merged_blocks": merged_blocks,
    }


def evaluate_case(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a top-level case payload and execute all operations."""
    if not isinstance(payload, dict):
        raise LayoutSchemaError("case payload must be an object")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise LayoutSchemaError("invalid case name")

    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise LayoutSchemaError("operations must be non-empty list")

    results = []
    for item in operations:
        if not isinstance(item, dict) or item.get("op") != "process":
            raise LayoutSchemaError("unsupported op")
        results.append(
            process_document(item.get("pages"), item.get("config"))
        )

    return {"name": name, "valid": True, "results": results, "error": None}

