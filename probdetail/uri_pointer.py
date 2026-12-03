"""RFC 3986 URI-reference resolution/normalization and RFC 6901 JSON Pointer helpers.

The resolver is deliberately self contained (no ``urljoin``) so that the
behaviour is predictable: it implements the RFC 3986 section 5.2 reference
resolution algorithm, including dot-segment removal, and then applies the
normalizations required by the project specification (case normalization of
scheme/host, percent-encoding hex digit normalization, and default port
removal).
"""
import re

# Characters that are never legal in a URI-reference.  RFC 3986 only permits
# printable US-ASCII apart from these excluded characters.
_ILLEGAL_CHARS = set(' <>"{}|\\^`')
_PERCENT_RE = re.compile(r"%([0-9A-Fa-f]{2})")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_HEX_DIGITS = set("0123456789ABCDEFabcdef")


def _validate_reference_chars(ref):
    """Reject characters which can never appear in a valid URI-reference."""
    if not isinstance(ref, str):
        raise ValueError("URI-reference must be a string")
    for index, char in enumerate(ref):
        code = ord(char)
        if code <= 0x20 or code >= 0x7F:
            # Includes space and all control characters; non-ASCII rejected.
            raise ValueError("URI-reference contains whitespace, control or non-ASCII characters")
        if char in _ILLEGAL_CHARS:
            raise ValueError(f"URI-reference contains illegal character {char!r}")
        if char == "%":
            if ref[index + 1:index + 3] == "" or any(
                c not in _HEX_DIGITS for c in ref[index + 1:index + 3]
            ):
                raise ValueError("URI-reference contains an invalid percent-encoding")
    if ref.count("#") > 1:
        raise ValueError("URI-reference contains more than one '#'")


def _split_authority(authority):
    """Split ``authority`` into (userinfo, host, port) and validate its shape."""
    if authority is None:
        return None, None, None
    userinfo = None
    hostport = authority
    if "@" in hostport:
        userinfo, hostport = hostport.rsplit("@", 1)
    port = None
    if hostport.startswith("["):
        end = hostport.find("]")
        if end == -1:
            raise ValueError("URI-reference has an unterminated IPv6 host")
        host = hostport[:end + 1]
        remainder = hostport[end + 1:]
        if remainder:
            if not remainder.startswith(":"):
                raise ValueError("URI-reference has an invalid host/port")
            port = remainder[1:]
    else:
        host, sep, rest = hostport.partition(":")
        if sep:
            port = rest
    if not host:
        raise ValueError("URI-reference has an empty host")
    if port is not None:
        if not port or not port.isdigit():
            raise ValueError("URI-reference has an invalid port")
    return userinfo, host, port


def _parse_reference(ref):
    """Parse a URI-reference into its RFC 3986 components.

    Query/fragment components use ``None`` to mean "undefined" and ``""`` to
    mean "defined but empty".
    """
    fragment = None
    if "#" in ref:
        ref, fragment = ref.split("#", 1)
    query = None
    if "?" in ref:
        ref, query = ref.split("?", 1)

    match = _SCHEME_RE.match(ref)
    if match:
        scheme = match.group(1)
        remainder = ref[match.end():]
    else:
        scheme = None
        remainder = ref

    authority = None
    path = remainder
    if remainder.startswith("//"):
        authority, _, tail = remainder[2:].partition("/")
        path = "/" + tail if _ else ""
    # ``/`` and rootless paths simply remain as the path.

    if authority is not None:
        _split_authority(authority)

    return {
        "scheme": scheme,
        "authority": authority,
        "path": path,
        "query": query,
        "fragment": fragment,
    }


def _remove_dot_segments(path):
    """RFC 3986 section 5.2.4 dot-segment removal."""
    output = ""
    while path:
        if path.startswith("../"):
            path = path[3:]
        elif path.startswith("./"):
            path = path[2:]
        elif path.startswith("/./"):
            path = "/" + path[3:]
        elif path == "/.":
            path = "/"
        elif path.startswith("/../"):
            path = "/" + path[4:]
            output = output.rsplit("/", 1)[0] if "/" in output else ""
        elif path == "/..":
            path = "/"
            output = output.rsplit("/", 1)[0] if "/" in output else ""
        elif path in (".", ".."):
            path = ""
        else:
            # Move the first path segment (including a leading "/") to output.
            start = 1 if path.startswith("/") else 0
            index = path.find("/", start)
            if index == -1:
                output += path
                path = ""
            else:
                output += path[:index]
                path = path[index:]
    return output


def _merge_paths(base, relative_path):
    """RFC 3986 section 5.2.3 merge operation."""
    if base["authority"] is not None and base["path"] == "":
        return "/" + relative_path
    if "/" in base["path"]:
        prefix = base["path"][:base["path"].rfind("/") + 1]
    else:
        prefix = ""
    return prefix + relative_path


def _resolve(base, ref, has_scheme):
    """Return a component mapping for the resolved reference."""
    components = {}
    if has_scheme:
        components["scheme"] = ref["scheme"]
        components["authority"] = ref["authority"]
        components["path"] = _remove_dot_segments(ref["path"])
        components["query"] = ref["query"]
    else:
        if base is None:
            raise ValueError("relative URI-reference requires a base_uri")
        components["scheme"] = base["scheme"]
        if ref["authority"] is not None:
            components["authority"] = ref["authority"]
            components["path"] = _remove_dot_segments(ref["path"])
            components["query"] = ref["query"]
        else:
            components["authority"] = base["authority"]
            if ref["path"] == "":
                components["path"] = base["path"]
                components["query"] = (
                    ref["query"] if ref["query"] is not None else base["query"]
                )
            else:
                if ref["path"].startswith("/"):
                    components["path"] = _remove_dot_segments(ref["path"])
                else:
                    components["path"] = _remove_dot_segments(
                        _merge_paths(base, ref["path"])
                    )
                components["query"] = ref["query"]
    components["fragment"] = ref["fragment"]
    return components


def _normalize_percent(text):
    if text is None:
        return None
    return _PERCENT_RE.sub(lambda m: "%" + m.group(1).upper(), text)


def _normalize_authority(authority, scheme):
    if authority is None:
        return None
    userinfo, host, port = _split_authority(authority)
    host = _normalize_percent(host).lower()
    if port is not None:
        default = {"http": 80, "https": 443}.get(scheme)
        if default is not None and int(port) == default:
            port = None
    rendered = host
    if port is not None:
        rendered += ":" + port
    if userinfo is not None:
        rendered = _normalize_percent(userinfo) + "@" + rendered
    return rendered


def _render_components(components):
    scheme = components["scheme"].lower()
    result = scheme + ":"
    authority = _normalize_authority(components["authority"], scheme)
    if authority is not None:
        result += "//" + authority
    result += _normalize_percent(components["path"])
    if components["query"] is not None:
        result += "?" + _normalize_percent(components["query"])
    if components["fragment"] is not None:
        result += "#" + _normalize_percent(components["fragment"])
    return result


def resolve_uri_reference(ref, base_uri=None):
    """Resolve and normalize an RFC 3986 URI-reference.

    ``ref`` must be a non-empty valid URI-reference.  Relative references
    require ``base_uri`` (an absolute URI without a fragment).
    """
    if not isinstance(ref, str) or not ref:
        raise ValueError("URI-reference must be a non-empty string")
    _validate_reference_chars(ref)
    parsed = _parse_reference(ref)
    has_scheme = parsed["scheme"] is not None

    base = None
    if not has_scheme:
        if base_uri is None:
            raise ValueError("relative URI-reference requires a base_uri")
        if not isinstance(base_uri, str) or not base_uri:
            raise ValueError("base_uri must be a non-empty string")
        _validate_reference_chars(base_uri)
        if "#" in base_uri:
            raise ValueError("base_uri must not contain a fragment")
        base = _parse_reference(base_uri)
        if base["scheme"] is None:
            raise ValueError("base_uri must be an absolute URI")

    components = _resolve(base, parsed, has_scheme)
    return _render_components(components)


def validate_json_pointer(pointer):
    """Validate RFC 6901 JSON Pointer syntax and return the pointer."""
    if not isinstance(pointer, str):
        raise ValueError("pointer must be a string")
    if pointer != "" and not pointer.startswith("/"):
        raise ValueError("pointer must be empty or start with '/'")
    index = 0
    while True:
        index = pointer.find("~", index)
        if index == -1:
            break
        if pointer[index + 1:index + 2] not in ("0", "1"):
            raise ValueError("pointer contains an invalid '~' escape")
        index += 2
    return pointer

