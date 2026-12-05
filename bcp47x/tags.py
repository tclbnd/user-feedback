"""Basic BCP 47 tag parser prototype."""


class Bcp47Error(ValueError):
    """Raised on schema or invalid range/tag arguments."""


def parse_tag(tag):
    if not isinstance(tag, str):
        raise Bcp47Error("tag must be a string")
    parts = tag.split("-")
    if not tag or any(not p or not p.isalnum() for p in parts):
        return {"valid_tag": False, "kind": None, "formatted": None, "canonical": None, "parts": None, "error": "invalid tag"}
    lang = parts[0].lower()
    script = None
    region = None
    for p in parts[1:]:
        if len(p) == 4 and p.isalpha() and script is None:
            script = p.title()
        elif (len(p) == 2 and p.isalpha()) or (len(p) == 3 and p.isdigit()):
            region = p.upper()
    out = [lang] + ([script] if script else []) + ([region] if region else [])
    fmt = "-".join(out)
    return {
        "valid_tag": True,
        "kind": "langtag",
        "formatted": fmt,
        "canonical": fmt,
        "parts": {"language": lang, "extlangs": [], "script": script, "region": region, "variants": [], "extensions": {}, "privateuse": None},
        "error": None,
    }


def canonicalize_tag(tag):
    res = parse_tag(tag)
    if not res["valid_tag"]:
        raise Bcp47Error(res["error"] or "invalid tag")
    return res["canonical"]
