"""Basic fixed-window chunker prototype."""
from .parser import ChunkSchemaError, parse_sections


def chunk_document(markdown, config=None):
    cfg = {"parent_max_chars": 800, "child_max_chars": 250, "child_overlap_chars": 40, "allow_oversize_atomic": True}
    if config:
        cfg.update(config)
    doc, sections = parse_sections(markdown)
    parents, children = [], []
    for idx, sec in enumerate(sections):
        pid = f"p{idx}"
        cid = f"c{idx}"
        sb = len(doc[:sec["start"]].encode("utf-8"))
        eb = sb + len(sec["text"].encode("utf-8"))
        parents.append({"id": pid, "heading_path": sec["heading_path"], "start_char": sec["start"], "end_char": sec["end"], "start_byte": sb, "end_byte": eb, "text": sec["text"], "child_ids": [cid]})
        children.append({"id": cid, "parent_id": pid, "heading_path": sec["heading_path"], "unit_type": "paragraph", "atomic": False, "oversized": False, "start_char": sec["start"], "end_char": sec["end"], "start_byte": sb, "end_byte": eb, "text": sec["text"]})
    return {"doc_chars": len(doc), "doc_bytes": len(doc.encode("utf-8")), "parents": parents, "children": children}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise ChunkSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict) or op.get("op") != "chunk":
                raise ChunkSchemaError("unsupported operation")
            res = chunk_document(op.get("markdown"), op.get("config"))
            results.append({"op": "chunk", **res})
        return {"name": name, "valid": True, "error": None, "results": results}
    except ChunkSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
