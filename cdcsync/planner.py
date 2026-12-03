"""Basic snapshot and incremental sync planner."""
from collections import Counter

from .chunker import CDCSyncError, chunk_text


def build_snapshot(documents, config=None):
    cfg = config or {}
    min_s, max_s, mb = cfg.get("min_size", 64), cfg.get("max_size", 512), cfg.get("mask_bits", 7)
    docs_out, ref_counts = {}, Counter()
    total_bytes = total_chunks = 0
    for doc in sorted(documents, key=lambda d: d["doc_id"]):
        chunks = chunk_text(doc["content"], min_s, max_s, mb)
        blen = len(doc["content"].encode("utf-8"))
        hashes = [c["hash"] for c in chunks]
        docs_out[doc["doc_id"]] = {"byte_length": blen, "chunk_hashes": hashes}
        total_bytes += blen
        total_chunks += len(hashes)
        ref_counts.update(hashes)
    unique = len(ref_counts)
    dedup = round((total_chunks - unique) / total_chunks, 6) if total_chunks else 0.0
    return {
        "op": "snapshot", "document_count": len(docs_out), "total_bytes": total_bytes,
        "total_chunks": total_chunks, "unique_chunks": unique, "dedup_ratio": dedup,
        "documents": docs_out, "ref_counts": dict(sorted(ref_counts.items())),
    }


def plan_sync(prev_documents, next_documents, config=None):
    cfg = config or {}
    min_s, max_s, mb = cfg.get("min_size", 64), cfg.get("max_size", 512), cfg.get("mask_bits", 7)
    prev_map = {d["doc_id"]: chunk_text(d["content"], min_s, max_s, mb) for d in prev_documents}
    next_map = {d["doc_id"]: chunk_text(d["content"], min_s, max_s, mb) for d in next_documents}
    prev_hashes = {c["hash"] for chs in prev_map.values() for c in chs}
    next_refs = Counter(c["hash"] for chs in next_map.values() for c in chs)

    chunks_to_embed, chunks_to_delete, doc_updates, written = [], [], [], []
    reused_bytes = next_total_bytes = next_total_chunks = 0
    for did in sorted(set(prev_map) | set(next_map)):
        pchs, nchs = prev_map.get(did), next_map.get(did)
        ph = [c["hash"] for c in pchs] if pchs is not None else []
        nh = [c["hash"] for c in nchs] if nchs is not None else []
        if pchs is None:
            action = "added"
        elif nchs is None:
            action = "deleted"
            chunks_to_delete.extend(ph)
        elif ph == nh:
            action = "unchanged"
        else:
            action = "modified"
        if action != "unchanged":
            written.append(did)
        if nchs is not None:
            for c in nchs:
                next_total_bytes += c["size"]
                next_total_chunks += 1
                if c["hash"] in prev_hashes:
                    reused_bytes += c["size"]
                else:
                    chunks_to_embed.append({"hash": c["hash"], "size": c["size"], "ref_count": 1, "doc_ids": [did]})
        common = sum((Counter(ph) & Counter(nh)).values())
        doc_updates.append({
            "doc_id": did, "action": action, "prev_chunk_count": len(ph), "next_chunk_count": len(nh),
            "reused_chunk_count": common, "new_chunk_count": len(nh) - common,
            "removed_chunk_count": len(ph) - common, "chunk_hashes": nh,
        })
    next_hashes = set(next_refs)
    return {
        "op": "sync", "prev_doc_count": len(prev_map), "next_doc_count": len(next_map),
        "next_total_bytes": next_total_bytes, "next_total_chunks": next_total_chunks,
        "next_unique_chunks": len(next_hashes), "reused_unique_chunks": len(prev_hashes & next_hashes),
        "reused_bytes": reused_bytes,
        "byte_reuse_ratio": round(reused_bytes / next_total_bytes, 6) if next_total_bytes else 0.0,
        "embed_savings_ratio": round((next_total_chunks - len(chunks_to_embed)) / next_total_chunks, 6) if next_total_chunks else 0.0,
        "written_doc_ids": written, "chunks_to_embed": chunks_to_embed,
        "chunks_to_delete": sorted(chunks_to_delete), "doc_updates": doc_updates,
        "next_ref_counts": dict(sorted(next_refs.items())),
    }


def evaluate_case(case_data, default_name="case"):
    name = case_data.get("name") or default_name if isinstance(case_data, dict) else default_name
    try:
        results = []
        for op in case_data.get("operations", []):
            kind = op.get("op")
            cfg = op.get("config") or {}
            if kind == "chunk":
                chs = chunk_text(op["content"], cfg.get("min_size", 64), cfg.get("max_size", 512), cfg.get("mask_bits", 7))
                results.append({"op": "chunk", "byte_length": len(op["content"].encode("utf-8")), "chunk_count": len(chs), "unique_chunk_count": len({c["hash"] for c in chs}), "chunks": chs})
            elif kind == "snapshot":
                results.append(build_snapshot(op["documents"], cfg))
            elif kind == "sync":
                results.append(plan_sync(op["prev_documents"], op["next_documents"], cfg))
            else:
                raise CDCSyncError(f"unknown op: {kind}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
