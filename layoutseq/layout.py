"""Document layout reading order and cross-page merge processor."""
from __future__ import annotations


class LayoutSchemaError(ValueError):
    """Raised when page, bbox, block, or config schema is invalid."""


def order_page_blocks(page_obj: dict, config: dict | None = None) -> tuple[list[dict], list[str]]:
    blocks = sorted(page_obj.get("blocks", []), key=lambda b: (b["bbox"][1], b["bbox"][0], b["id"]))
    return blocks, []


def process_document(pages: list[dict], config: dict | None = None) -> dict:
    page_orders = {}
    merged = []
    for p in pages:
        ordered, _ = order_page_blocks(p, config)
        page_orders[str(p["page"])] = [b["id"] for b in ordered]
        for b in ordered:
            merged.append({
                "id": b["id"],
                "source_ids": [b["id"]],
                "pages": [p["page"]],
                "type": b["type"],
                "text": b.get("text", ""),
                "rows": b.get("rows"),
                "has_header_row": b.get("has_header_row", False),
                "deduped_headers": 0,
            })
    return {
        "op": "process",
        "dropped_ids": [],
        "page_orders": page_orders,
        "merged_blocks": merged,
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise LayoutSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise LayoutSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "process":
            raise LayoutSchemaError("unsupported op")
        results.append(process_document(item["pages"], item.get("config")))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
