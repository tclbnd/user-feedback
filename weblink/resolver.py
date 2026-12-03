"""Basic Link URI resolver and indexer prototype."""
from urllib.parse import urljoin

from .parser import LinkParseError, parse_raw_links


def resolve_uri(base_url, ref):
    return urljoin(base_url, ref)


def parse_link_headers(headers, base_url):
    if not isinstance(base_url, str) or not base_url:
        raise LinkParseError("base_url is required")
    links = []
    for item in parse_raw_links(headers):
        s = item["singles"]
        rel = s.get("rel")
        if not rel:
            continue
        links.append({
            "target": resolve_uri(base_url, item["raw_target"]),
            "raw_target": item["raw_target"],
            "context": base_url,
            "rels": [rel.lower()],
            "title": s.get("title"),
            "title_lang": None,
            "type": s.get("type"),
            "media": s.get("media"),
            "hreflang": [],
            "extensions": {},
        })
    return links


def build_link_index(links):
    by_rel = {}
    by_ctx = {}
    for idx, lk in enumerate(links):
        for r in lk["rels"]:
            by_rel.setdefault(r, []).append({"target": lk["target"], "context": lk["context"], "title": lk["title"], "index": idx})
        by_ctx.setdefault(lk["context"], []).append({"target": lk["target"], "rels": list(lk["rels"]), "index": idx})
    return {
        "by_rel": {k: by_rel[k] for k in sorted(by_rel)},
        "by_context": {k: by_ctx[k] for k in sorted(by_ctx)},
    }


def query_links(links, base_url, rel=None, context=None):
    return [lk for lk in links if (rel is None or rel in lk["rels"]) and (context is None or lk["context"] == context)]


def serialize_links(links, base_url=None):
    return ", ".join(f'<{lk["target"]}>; rel="{" ".join(lk["rels"])}"' for lk in links)


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise LinkParseError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                links = parse_link_headers(op.get("headers"), op.get("base_url"))
                out = {"links": links, "index": build_link_index(links)}
            elif k == "query":
                links = parse_link_headers(op.get("headers"), op.get("base_url"))
                matched = query_links(links, op.get("base_url"), rel=op.get("rel"), context=op.get("context"))
                out = {"links": matched, "count": len(matched)}
            elif k == "serialize":
                links = parse_link_headers(op.get("headers"), op.get("base_url")) if "headers" in op else op.get("links", [])
                out = {"header": serialize_links(links, base_url=op.get("base_url"))}
            else:
                raise LinkParseError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except LinkParseError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
