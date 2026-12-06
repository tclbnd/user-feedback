"""Package URL parsing, canonical form and batch grouping."""
from urllib.parse import quote, unquote

ERROR_CODES = (
    "INVALID_SCHEME",
    "INVALID_TYPE",
    "INVALID_ENCODING",
    "MISSING_NAME",
    "MISSING_NAMESPACE",
    "UNEXPECTED_NAMESPACE",
    "INVALID_QUALIFIER",
    "DUPLICATE_QUALIFIER",
    "INVALID_SUBPATH",
)
_ITEM_FIELDS = ("purl", "type", "namespace", "name", "version", "qualifiers", "subpath")


class PurlError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class BatchError(ValueError):
    pass


def parse(text):
    """Split a purl string into its components."""
    rest = text
    subpath = None
    if "#" in rest:
        rest, raw = rest.split("#", 1)
        subpath = unquote(raw.strip("/")) or None

    qualifiers = {}
    if "?" in rest:
        rest, query = rest.split("?", 1)
        for pair in query.split("&"):
            if not pair:
                continue
            key, _, value = pair.partition("=")
            if not key:
                raise PurlError("INVALID_QUALIFIER", pair)
            qualifiers[key] = unquote(value)

    scheme, sep, rest = rest.partition(":")
    if not sep or scheme != "pkg":
        raise PurlError("INVALID_SCHEME", scheme)
    if "/" not in rest:
        raise PurlError("MISSING_NAME", rest)
    purl_type, rest = rest.split("/", 1)
    purl_type = purl_type.lower()
    if not purl_type:
        raise PurlError("INVALID_TYPE", purl_type)

    version = None
    if "@" in rest:
        rest, version = rest.split("@", 1)
        version = unquote(version)

    parts = rest.split("/")
    name = unquote(parts[-1])
    if not name:
        raise PurlError("MISSING_NAME", text)
    namespace = "/".join(unquote(p) for p in parts[:-1]) or None
    return {
        "type": purl_type,
        "namespace": namespace,
        "name": name,
        "version": version,
        "qualifiers": qualifiers,
        "subpath": subpath,
    }


def to_string(p):
    """Build the purl string for parsed components."""
    out = "pkg:" + p["type"] + "/"
    if p["namespace"]:
        out += quote(p["namespace"]) + "/"
    out += quote(p["name"], safe="")
    if p["version"]:
        out += "@" + quote(p["version"], safe="")
    if p["qualifiers"]:
        out += "?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in p["qualifiers"].items())
    if p["subpath"]:
        out += "#" + quote(p["subpath"])
    return out


def canonicalize(text):
    return to_string(parse(text))


def evaluate_item(index, text):
    row = {"index": index, "input": text, "ok": True, "error": None}
    try:
        parsed = parse(text)
        row["purl"] = to_string(parsed)
        row.update(parsed)
    except PurlError as exc:
        row.update(ok=False, error=exc.code)
        row.update({key: None for key in _ITEM_FIELDS})
    return row


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise BatchError("batch must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise BatchError("name must be a non-empty string")
    purls = payload.get("purls")
    if not isinstance(purls, list):
        raise BatchError("purls must be an array")
    items = [evaluate_item(i, text) for i, text in enumerate(purls)]
    groups = {}
    for row in items:
        if row["ok"]:
            groups.setdefault(row["purl"], []).append(row["index"])
    return {
        "name": name,
        "valid": True,
        "error": None,
        "items": items,
        "groups": [{"purl": k, "indexes": v} for k, v in sorted(groups.items())],
    }
