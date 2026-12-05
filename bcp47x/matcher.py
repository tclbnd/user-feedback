"""Basic RFC 4647 matcher prototype."""
from .tags import Bcp47Error, parse_tag


def basic_filter(ranges, tags):
    out = []
    for rng in ranges:
        rl = rng.lower()
        for t in tags:
            if rl == "*" or t.lower().startswith(rl):
                if t not in out:
                    out.append(t)
    return out


def extended_filter(ranges, tags):
    return basic_filter(ranges, tags)


def lookup_tag(ranges, tags, default=None):
    tried = []
    tag_map = {t.lower(): t for t in tags}
    for rng in ranges:
        cur = rng.lower()
        tried.append(cur)
        if cur in tag_map:
            return {"matched": tag_map[cur], "used_default": False, "tried": tried}
    return {"matched": default, "used_default": True, "tried": tried}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise Bcp47Error("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise Bcp47Error("operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                results.append({"op": "parse", **parse_tag(op.get("tag"))})
            elif kind == "basic_filter":
                results.append({"op": "basic_filter", "matches": basic_filter(op["ranges"], op["tags"])})
            elif kind == "extended_filter":
                results.append({"op": "extended_filter", "matches": extended_filter(op["ranges"], op["tags"])})
            elif kind == "lookup":
                results.append({"op": "lookup", **lookup_tag(op["ranges"], op["tags"], op.get("default"))})
            else:
                raise Bcp47Error(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
