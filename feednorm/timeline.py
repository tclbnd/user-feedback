"""Combine the entries of several feeds into one deduplicated timeline."""
from functools import cmp_to_key

from .reader import FeedError, read_source

FIELDS = ("id", "source", "title", "summary", "link", "published", "updated")


def normalize_case(case):
    if not isinstance(case, dict) or not isinstance(case.get("name"), str) or not case["name"]:
        raise FeedError("name must be a non-empty string")
    sources = case.get("sources")
    if not isinstance(sources, list) or not sources:
        raise FeedError("sources must be a non-empty list")

    infos = []
    entries = []
    source_order = {}
    duplicates = 0
    for src_index, src in enumerate(sources):
        sid = src.get("id") if isinstance(src, dict) else None
        if sid in source_order:
            raise FeedError(f"duplicate source id: {sid!r}")
        source_order[sid] = src_index
        info, items = read_source(src)
        infos.append({"id": sid, "format": info["format"], "title": info["title"],
                      "link": info["link"], "count": len(items)})
        for doc_index, item in enumerate(items):
            item["source"] = sid
            item["_source_index"] = src_index
            item["_doc_index"] = doc_index
            entries.append(item)

    # Deduplicate by id: keep the latest updated (null is earliest),
    # ties keep the entry seen first; entries without an id never merge.
    chosen = {}
    idless = []
    for entry in entries:
        eid = entry["id"]
        if eid is None:
            idless.append(entry)
            continue
        current = chosen.get(eid)
        if current is None:
            chosen[eid] = entry
            continue
        duplicates += 1
        if _is_later(entry["updated"], current["updated"]):
            chosen[eid] = entry

    kept = list(chosen.values()) + idless
    kept.sort(key=cmp_to_key(_compare_entries))

    return {"name": case["name"], "valid": True, "error": None, "sources": infos,
            "entries": [{k: e[k] for k in FIELDS} for e in kept], "duplicates": duplicates}


def _is_later(candidate, current):
    """True if ``candidate`` has a strictly later updated than ``current``."""
    if candidate is None:
        return False
    if current is None:
        return True
    return candidate > current


def _compare_entries(left, right):
    # updated descending, null updated last; ties fall back to source order
    # and then to the entry's position inside its document.
    if left["updated"] is None and right["updated"] is None:
        pass
    elif left["updated"] is None:
        return 1
    elif right["updated"] is None:
        return -1
    elif left["updated"] != right["updated"]:
        return -1 if left["updated"] > right["updated"] else 1
    if left["_source_index"] != right["_source_index"]:
        return -1 if left["_source_index"] < right["_source_index"] else 1
    if left["_doc_index"] != right["_doc_index"]:
        return -1 if left["_doc_index"] < right["_doc_index"] else 1
    return 0
