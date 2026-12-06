"""Package URL parsing, canonical form and batch grouping.

Implements the purl-spec (ECMA-427) component rules together with the
repository conventions documented in README.md. Every component is
percent-decoded strictly (malformed escapes raise INVALID_ENCODING),
type-specific normalization is applied, and the canonical string is built by
re-encoding with only RFC 3986 unreserved characters and ``:`` left literal.
"""
import re
from urllib.parse import quote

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

_HEX = "0123456789ABCDEFabcdef"
_TYPE_RE = re.compile(r"^[A-Za-z0-9.+\-]+$")
_QUALIFIER_KEY_RE = re.compile(r"^[a-z0-9._-]+$")
# Types whose namespace and name are case-insensitive and emitted lower-cased.
_LOWERCASE_TYPES = frozenset(("npm", "golang", "github", "bitbucket", "composer"))


class PurlError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class BatchError(ValueError):
    pass


def _decode(text):
    """Strict percent-decoding per RFC 3986, decoded as UTF-8.

    Every percent sign must be followed by two hex digits and the resulting
    bytes must form valid UTF-8.  Plain ASCII and non-ASCII characters are
    preserved unchanged.
    """
    out = bytearray()
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "%":
            if i + 2 >= length or text[i + 1] not in _HEX or text[i + 2] not in _HEX:
                raise PurlError("INVALID_ENCODING", text)
            out.append(int(text[i + 1:i + 3], 16))
            i += 3
        else:
            out.extend(ch.encode("utf-8"))
            i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PurlError("INVALID_ENCODING", text) from exc


def _encode(text):
    """Canonical percent-encoding: RFC 3986 unreserved characters plus ':'."""
    return quote(text, safe=":")


def _parse_subpath(raw):
    """Strip leading/trailing slashes and empty segments; validate each."""
    segments = [segment for segment in raw.split("/") if segment]
    decoded = []
    for segment in segments:
        value = _decode(segment)
        if value in (".", ".."):
            raise PurlError("INVALID_SUBPATH", raw)
        decoded.append(value)
    return "/".join(decoded) or None


def _parse_qualifiers(query):
    qualifiers = {}
    for pair in query.split("&"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        if not key:
            raise PurlError("INVALID_QUALIFIER", pair)
        # Qualifier keys are case-insensitive and use the unreserved alphabet.
        key = key.lower()
        if not _QUALIFIER_KEY_RE.match(key) or key[0].isdigit():
            raise PurlError("INVALID_QUALIFIER", pair)
        value = _decode(value)
        if value == "":
            # Empty-valued qualifiers are dropped, never indexed.
            continue
        if key in qualifiers:
            raise PurlError("DUPLICATE_QUALIFIER", key)
        qualifiers[key] = value
    return qualifiers


def parse(text):
    """Split a purl string into its decoded, normalized components."""
    rest = text

    subpath = None
    if "#" in rest:
        rest, raw = rest.split("#", 1)
        subpath = _parse_subpath(raw)

    qualifiers = {}
    if "?" in rest:
        rest, query = rest.split("?", 1)
        qualifiers = _parse_qualifiers(query)

    scheme, sep, rest = rest.partition(":")
    if not sep or scheme.lower() != "pkg":
        raise PurlError("INVALID_SCHEME", scheme)
    # Extra slashes between scheme and type are ignored.
    rest = rest.lstrip("/")
    if "/" not in rest:
        raise PurlError("MISSING_NAME", rest)
    purl_type, rest = rest.split("/", 1)
    if not purl_type or not _TYPE_RE.match(purl_type) or purl_type[0].isdigit():
        raise PurlError("INVALID_TYPE", purl_type)
    purl_type = purl_type.lower()

    # A '@' only introduces a version when no '/' follows it: the '@' inside an
    # npm scope (e.g. pkg:npm/@types/node) is part of the namespace, so a
    # version must not be invented for a version-less scoped coordinate.
    version = None
    at_index = rest.rfind("@")
    if at_index != -1 and "/" not in rest[at_index:]:
        rest, raw_version = rest[:at_index], rest[at_index + 1:]
        version = _decode(raw_version)

    parts = rest.split("/")
    name = _decode(parts[-1])
    if not name:
        raise PurlError("MISSING_NAME", text)
    namespace_parts = [_decode(part) for part in parts[:-1] if part]
    namespace = "/".join(namespace_parts) or None

    if purl_type == "pypi":
        if namespace is not None:
            raise PurlError("UNEXPECTED_NAMESPACE", namespace)
        name = name.lower().replace("_", "-")
    elif purl_type == "maven":
        if namespace is None:
            raise PurlError("MISSING_NAMESPACE", name)
    elif purl_type in _LOWERCASE_TYPES:
        if namespace is not None:
            namespace = namespace.lower()
        name = name.lower()

    return {
        "type": purl_type,
        "namespace": namespace,
        "name": name,
        "version": version,
        "qualifiers": qualifiers,
        "subpath": subpath,
    }


def to_string(p):
    """Build the canonical purl string for parsed components."""
    out = "pkg:" + p["type"] + "/"
    namespace = p.get("namespace")
    if namespace:
        out += "/".join(_encode(part) for part in namespace.split("/")) + "/"
    out += _encode(p["name"])
    version = p.get("version")
    if version:
        out += "@" + _encode(version)
    qualifiers = p.get("qualifiers")
    if qualifiers:
        pairs = "&".join(f"{key}={_encode(value)}" for key, value in sorted(qualifiers.items()))
        out += "?" + pairs
    subpath = p.get("subpath")
    if subpath:
        out += "#" + "/".join(_encode(part) for part in subpath.split("/"))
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
    if set(payload) != {"name", "purls"}:
        raise BatchError("batch must contain only 'name' and 'purls'")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise BatchError("name must be a non-empty string")
    purls = payload.get("purls")
    if not isinstance(purls, list) or len(purls) > 5000:
        raise BatchError("purls must be an array of at most 5000 entries")
    if any(not isinstance(text, str) or not text for text in purls):
        raise BatchError("purls must be non-empty strings")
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
        "groups": [{"purl": key, "indexes": indexes} for key, indexes in sorted(groups.items())],
    }
