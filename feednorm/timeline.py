"""Combine the entries of several feeds into one timeline."""
from .reader import FeedError, read_source

FIELDS = ("id", "source", "title", "summary", "link", "published", "updated")


def normalize_case(case):
    if not isinstance(case, dict) or not isinstance(case.get("name"), str) or not case["name"]:
        raise FeedError("name must be a non-empty string")
    sources = case.get("sources")
    if not isinstance(sources, list) or not sources:
        raise FeedError("sources must be a non-empty list")
    infos, entries, seen, duplicates = [], [], set(), 0
    for src in sources:
        info, items = read_source(src)
        infos.append({"id": src["id"], **info, "count": len(items)})
        for item in items:
            item["source"] = src["id"]
            if item["id"] in seen:
                duplicates += 1
                continue
            seen.add(item["id"])
            entries.append(item)
    entries.sort(key=lambda e: (e["updated"] or "", e["id"] or ""), reverse=True)
    return {"name": case["name"], "valid": True, "error": None, "sources": infos,
            "entries": [{k: e[k] for k in FIELDS} for e in entries], "duplicates": duplicates}
