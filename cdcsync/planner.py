"""Snapshot building and incremental sync planning for cdcsync.

The planner turns document lists into content-defined chunk sequences and
maintains a *global* fingerprint reference count across every chunk
occurrence (within a document and across documents).  A fingerprint is
embedded at most once per sync: only hashes absent from the previous
snapshot enter ``chunks_to_embed``.  A fingerprint enters
``chunks_to_delete`` only when its global reference count drops to zero in
the next snapshot, so shared blocks referenced by surviving documents are
never reclaimed.
"""
from collections import Counter

from .chunker import (
    CDCSyncError,
    DEFAULT_MASK_BITS,
    DEFAULT_MAX_SIZE,
    DEFAULT_MIN_SIZE,
    chunk_text,
    validate_chunk_config,
)

__all__ = ["build_snapshot", "plan_sync", "evaluate_case"]


def _config_values(config):
    """Extract and validate ``(min_size, max_size, mask_bits)`` from a config."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise CDCSyncError("config must be a JSON object")
    min_size = config.get("min_size", DEFAULT_MIN_SIZE)
    max_size = config.get("max_size", DEFAULT_MAX_SIZE)
    mask_bits = config.get("mask_bits", DEFAULT_MASK_BITS)
    return validate_chunk_config(min_size, max_size, mask_bits)


def _validate_documents(documents, label):
    """Validate the document-list contract.

    ``documents`` must be a list of objects with a non-empty string
    ``doc_id`` and a string ``content``; ``doc_id`` values must be unique.
    Empty lists and empty contents are allowed.
    """
    if not isinstance(documents, list):
        raise CDCSyncError(label + " must be a list of documents")
    seen = set()
    for position, doc in enumerate(documents):
        where = label + "[" + str(position) + "]"
        if not isinstance(doc, dict):
            raise CDCSyncError(where + " must be a document object")
        doc_id = doc.get("doc_id")
        if not isinstance(doc_id, str) or doc_id == "":
            raise CDCSyncError(where + " requires a non-empty string doc_id")
        content = doc.get("content")
        if not isinstance(content, str):
            raise CDCSyncError(where + " requires a string content")
        if doc_id in seen:
            raise CDCSyncError("duplicate doc_id in " + label + ": " + doc_id)
        seen.add(doc_id)
    return documents


def _index_documents(documents, min_size, max_size, mask_bits, label="documents"):
    """Chunk every document and build global/reference bookkeeping.

    Returns a dict with per-document chunk data, the global occurrence
    ``Counter`` of hashes, a hash->byte-size map and aggregate totals.
    Documents are processed in ``doc_id`` order so all derived structures
    are deterministic.
    """
    _validate_documents(documents, label)

    docs = {}
    ref_counts = Counter()
    size_by_hash = {}
    total_bytes = 0
    total_chunks = 0

    for doc in sorted(documents, key=lambda item: item["doc_id"]):
        doc_id = doc["doc_id"]
        content = doc["content"]
        chunks = chunk_text(content, min_size, max_size, mask_bits)
        byte_length = len(content.encode("utf-8"))
        hashes = [chunk["hash"] for chunk in chunks]

        docs[doc_id] = {
            "byte_length": byte_length,
            "chunks": chunks,
            "hashes": hashes,
            "counter": Counter(hashes),
        }
        total_bytes += byte_length
        total_chunks += len(hashes)
        ref_counts.update(hashes)
        for chunk in chunks:
            # Identical fingerprints always identify identical byte content
            # under the deterministic chunker; keep the first observed size.
            size_by_hash.setdefault(chunk["hash"], chunk["size"])

    return {
        "docs": docs,
        "ref_counts": ref_counts,
        "size_by_hash": size_by_hash,
        "total_bytes": total_bytes,
        "total_chunks": total_chunks,
        "unique_chunks": len(ref_counts),
    }


def build_snapshot(documents, config=None):
    """Build the chunk snapshot for a document list.

    Output shape follows the ``snapshot`` operation contract in README.md:
    sorted document map, sorted global ``ref_counts`` and dedup metrics.
    """
    min_size, max_size, mask_bits = _config_values(config)
    index = _index_documents(
        documents, min_size, max_size, mask_bits, label="documents"
    )

    documents_out = {
        doc_id: {
            "byte_length": data["byte_length"],
            "chunk_hashes": list(data["hashes"]),
        }
        for doc_id, data in index["docs"].items()
    }

    total_chunks = index["total_chunks"]
    unique_chunks = index["unique_chunks"]
    dedup_ratio = (
        round((total_chunks - unique_chunks) / total_chunks, 6)
        if total_chunks > 0
        else 0.0
    )

    return {
        "op": "snapshot",
        "document_count": len(documents_out),
        "total_bytes": index["total_bytes"],
        "total_chunks": total_chunks,
        "unique_chunks": unique_chunks,
        "dedup_ratio": dedup_ratio,
        "documents": documents_out,
        "ref_counts": dict(sorted(index["ref_counts"].items())),
    }


def plan_sync(prev_documents, next_documents, config=None):
    """Plan the minimal vector-index transition from prev to next documents.

    Both sides are chunked with the same validated CDC config.  The plan
    deduplicates newly introduced fingerprints globally, protects shared
    blocks via reference counts, classifies every document and reports
    reuse/savings metrics.
    """
    min_size, max_size, mask_bits = _config_values(config)
    prev = _index_documents(
        prev_documents, min_size, max_size, mask_bits, label="prev_documents"
    )
    nxt = _index_documents(
        next_documents, min_size, max_size, mask_bits, label="next_documents"
    )

    prev_refs = prev["ref_counts"]
    next_refs = nxt["ref_counts"]
    prev_hashes = set(prev_refs)
    next_hashes = set(next_refs)

    # Every newly introduced fingerprint is embedded exactly once, even if
    # it recurs inside one document or is shared by many documents.
    chunks_to_embed = []
    for digest in sorted(next_hashes - prev_hashes):
        doc_ids = sorted(
            doc_id
            for doc_id, data in nxt["docs"].items()
            if digest in data["counter"]
        )
        chunks_to_embed.append({
            "hash": digest,
            "size": nxt["size_by_hash"][digest],
            "ref_count": next_refs[digest],
            "doc_ids": doc_ids,
        })

    # Absent from the next snapshot => global reference count is zero.
    # Hashes still referenced by any next document (including shared blocks
    # whose owning document was deleted) are deliberately excluded.
    chunks_to_delete = sorted(prev_hashes - next_hashes)

    doc_updates = []
    written_doc_ids = []
    reused_bytes = 0
    next_total_bytes = 0
    next_total_chunks = 0

    for doc_id in sorted(set(prev["docs"]) | set(nxt["docs"])):
        prev_data = prev["docs"].get(doc_id)
        next_data = nxt["docs"].get(doc_id)

        prev_hashes_list = list(prev_data["hashes"]) if prev_data is not None else []
        next_hashes_list = list(next_data["hashes"]) if next_data is not None else []
        prev_counter = prev_data["counter"] if prev_data is not None else Counter()
        next_counter = next_data["counter"] if next_data is not None else Counter()

        if prev_data is None:
            action = "added"
        elif next_data is None:
            action = "deleted"
        elif prev_hashes_list == next_hashes_list:
            action = "unchanged"
        else:
            action = "modified"

        if action != "unchanged":
            written_doc_ids.append(doc_id)

        # Byte/occurrence accounting over the next side, with multiplicity.
        if next_data is not None:
            for chunk in next_data["chunks"]:
                next_total_bytes += chunk["size"]
                next_total_chunks += 1
                if chunk["hash"] in prev_hashes:
                    reused_bytes += chunk["size"]

        reused_chunk_count = sum((prev_counter & next_counter).values())
        doc_updates.append({
            "doc_id": doc_id,
            "action": action,
            "prev_chunk_count": len(prev_hashes_list),
            "next_chunk_count": len(next_hashes_list),
            "reused_chunk_count": reused_chunk_count,
            "new_chunk_count": len(next_hashes_list) - reused_chunk_count,
            "removed_chunk_count": len(prev_hashes_list) - reused_chunk_count,
            # Deleted documents report an empty sequence per contract.
            "chunk_hashes": next_hashes_list,
        })

    byte_reuse_ratio = (
        round(reused_bytes / next_total_bytes, 6)
        if next_total_bytes > 0
        else 0.0
    )
    embed_savings_ratio = (
        round((next_total_chunks - len(chunks_to_embed)) / next_total_chunks, 6)
        if next_total_chunks > 0
        else 0.0
    )

    return {
        "op": "sync",
        "prev_doc_count": len(prev["docs"]),
        "next_doc_count": len(nxt["docs"]),
        "next_total_bytes": next_total_bytes,
        "next_total_chunks": next_total_chunks,
        "next_unique_chunks": len(next_hashes),
        "reused_unique_chunks": len(prev_hashes & next_hashes),
        "reused_bytes": reused_bytes,
        "byte_reuse_ratio": byte_reuse_ratio,
        "embed_savings_ratio": embed_savings_ratio,
        "written_doc_ids": written_doc_ids,
        "chunks_to_embed": chunks_to_embed,
        "chunks_to_delete": chunks_to_delete,
        "doc_updates": doc_updates,
        "next_ref_counts": dict(sorted(next_refs.items())),
    }


def evaluate_case(case_data, default_name="case"):
    """Evaluate one CLI case object and return the canonical report."""
    if not isinstance(case_data, dict):
        return {
            "name": default_name,
            "valid": False,
            "error": "case must be a JSON object",
            "results": [],
        }

    name = case_data.get("name") or default_name
    try:
        operations = case_data.get("operations")
        if not isinstance(operations, list) or len(operations) == 0:
            raise CDCSyncError("operations must be a non-empty list")

        results = []
        for operation in operations:
            if not isinstance(operation, dict):
                raise CDCSyncError("each operation must be a JSON object")
            kind = operation.get("op")
            config = operation.get("config") or {}

            if kind == "chunk":
                content = operation.get("content")
                if not isinstance(content, str):
                    raise CDCSyncError("chunk operation requires a string 'content'")
                min_size, max_size, mask_bits = _config_values(config)
                chunks = chunk_text(content, min_size, max_size, mask_bits)
                results.append({
                    "op": "chunk",
                    "byte_length": len(content.encode("utf-8")),
                    "chunk_count": len(chunks),
                    "unique_chunk_count": len({c["hash"] for c in chunks}),
                    "chunks": chunks,
                })
            elif kind == "snapshot":
                results.append(build_snapshot(operation.get("documents"), config))
            elif kind == "sync":
                results.append(plan_sync(
                    operation.get("prev_documents"),
                    operation.get("next_documents"),
                    config,
                ))
            else:
                raise CDCSyncError("unknown op: " + repr(kind))

        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:  # report any failure as an invalid case
        return {"name": name, "valid": False, "error": str(exc), "results": []}
