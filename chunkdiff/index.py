"""Apply document updates and summarize the current index."""
import hashlib
import re


class ChunkDiffError(ValueError):
    """Invalid case input."""


def chunk_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def vector_id(text):
    return "vec-" + chunk_hash(text)[:16]


def merkle_root(leaves):
    if not leaves:
        return hashlib.sha256(b"").digest()
    root = hashlib.sha256(b"\x00" + leaves[0]).digest()
    for leaf in leaves[1:]:
        node = hashlib.sha256(b"\x00" + leaf).digest()
        root = hashlib.sha256(b"\x01" + root + node).digest()
    return root


def doc_root(chunks):
    return merkle_root([chunk["text"].encode("utf-8") for chunk in chunks]).hex()


def update(docs, request):
    op, doc_id = request["op"], request["doc_id"]
    old = docs.get(doc_id, [])
    if op == "upsert":
        new = request["chunks"]
        docs[doc_id] = new
    elif op == "delete":
        del docs[doc_id]
        new = []
    else:
        raise ChunkDiffError(f"unsupported operation: {op}")

    before = {chunk["chunk_id"]: chunk["text"] for chunk in old}
    after = {chunk["chunk_id"]: chunk["text"] for chunk in new}
    common = before.keys() & after.keys()
    changed = {key for key in common if before[key] != after[key]}
    return dict(
        op=op, doc_id=doc_id, root=doc_root(new) if op == "upsert" else None,
        added=sorted(after.keys() - before.keys()), removed=sorted(before.keys() - after.keys()),
        changed=sorted(changed), unchanged=sorted(common - changed),
    ), {vector_id(text) for text in before.values()} - {vector_id(text) for text in after.values()}


def summarize(docs, version, queries):
    postings = {}
    indexed = set()
    documents = []
    for doc_id, chunks in sorted(docs.items()):
        documents.append(dict(doc_id=doc_id, root=doc_root(chunks), chunks=len(chunks)))
        for chunk in chunks:
            indexed.add(vector_id(chunk["text"]))
            ref = f"{doc_id}#{chunk['chunk_id']}"
            for term in set(re.findall(r"[0-9a-z]+", chunk["text"].lower())):
                postings.setdefault(term, set()).add(ref)
    return dict(
        version=version, documents=documents, vectors=len(indexed), terms=len(postings),
        postings=sum(map(len, postings.values())),
        query_hits={query: sorted(postings.get(query.lower(), ())) for query in queries},
    )


def evaluate_case(payload):
    snapshot = payload["snapshot"]
    docs = {doc["doc_id"]: doc["chunks"] for doc in snapshot["documents"]}
    version = snapshot["version"]
    batches = []
    for batch in payload["batches"]:
        reports, reclaimed = [], set()
        for request in batch["ops"]:
            report, removed = update(docs, request)
            reports.append(report)
            reclaimed.update(removed)
        version = batch["version"]
        reembed = sum(len(report["added"]) + len(report["changed"]) for report in reports)
        batches.append(dict(batch_id=batch["batch_id"], status="committed", error_code=None,
                            failed_op=None, version=version, ops=reports, reembed=reembed,
                            reclaimed_vectors=sorted(reclaimed)))
    final = summarize(docs, version, payload.get("queries", []))
    return dict(name=payload["name"], valid=True, error=None, batches=batches, final=final)
