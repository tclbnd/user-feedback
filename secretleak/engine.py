"""Scan tool output and log chunks for registered secrets and mask them."""
import json

KINDS = ("text", "json")


class LeakError(ValueError):
    """Input document does not follow the case schema."""


def scan(text, secrets):
    """Return (start, end, secret_id, encoding) for every literal occurrence."""
    hits = []
    for sec in secrets:
        value = sec["value"]
        i = text.find(value)
        while i >= 0:
            hits.append((i, i + len(value), sec["id"], "plain"))
            i = text.find(value, i + len(value))
    return sorted(hits)


def redact(text, spans):
    out, pos = [], 0
    for start, end, sid in sorted(spans):
        out.append(text[pos:start])
        out.append(f"[REDACTED:{sid}]")
        pos = end
    out.append(text[pos:])
    return "".join(out)


def walk_json(node, path, secrets, findings, index):
    if isinstance(node, str):
        hits = scan(node, secrets)
        for start, end, sid, enc in hits:
            findings.append(dict(chunk_index=index, path=path, start=start, end=end, secret_id=sid,
                                 encoding=enc, split=False))
        return redact(node, [h[:3] for h in hits])
    if isinstance(node, list):
        return [walk_json(v, f"{path}/{i}", secrets, findings, index) for i, v in enumerate(node)]
    if isinstance(node, dict):
        return {k: walk_json(v, f"{path}/{k}", secrets, findings, index) for k, v in node.items()}
    return node


def evaluate_case(case):
    if not isinstance(case, dict) or not case.get("name"):
        raise LeakError("case needs a non-empty name")
    secrets = case.get("secrets") or []
    chunks = sorted(case.get("chunks") or [], key=lambda c: c["index"])
    if not secrets or not chunks:
        raise LeakError("secrets and chunks must be non-empty")
    findings, out = [], []
    for c in chunks:
        kind = c.get("kind", "text")
        if kind not in KINDS:
            raise LeakError(f"unknown chunk kind {kind!r}")
        if kind == "json":
            doc = walk_json(json.loads(c["content"]), "", secrets, findings, c["index"])
            content = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
        else:
            hits = scan(c["content"], secrets)
            for start, end, sid, enc in hits:
                findings.append(dict(chunk_index=c["index"], path=None, start=start, end=end, secret_id=sid,
                                     encoding=enc, split=False))
            content = redact(c["content"], [h[:3] for h in hits])
        out.append({"index": c["index"], "kind": kind, "content": content})
    findings.sort(key=lambda f: (f["chunk_index"], f["start"], f["end"], f["secret_id"], f["path"] or ""))
    leaked = sorted({f["secret_id"] for f in findings})
    return {"name": case["name"], "valid": True, "error": None, "leaked": leaked, "findings": findings, "chunks": out}
