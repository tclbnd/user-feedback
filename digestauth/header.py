"""RFC 7616 Digest header parsing, RFC 5987 ext-values and URI helpers."""
from collections import namedtuple

# RFC 7230 tchar
_TCHAR = set("!#$%&'*+-.^_`|~") | set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
# RFC 5987 attr-char (excludes '&', '+', '$' and most punctuation)
_ATTR_CHAR = set("!#$&+-.^_`|~") | set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_HEX = set("0123456789abcdefABCDEF")
_DEFAULT_PORTS = {"http": 80, "https": 443}


class DigestError(ValueError):
    """Raised on malformed input cases, headers, or arguments."""


def _is_control(ch):
    o = ord(ch)
    return o <= 0x08 or 0x0A <= o <= 0x1F or o == 0x7F


def parse_auth_header(header, expected_scheme="Digest"):
    """Parse a Digest-style auth header into a lowercased-key dict.

    Supports quoted-string values with embedded commas/equals and
    backslash quoted-pairs, OWS around separators, unquoted tokens,
    and rejects control chars, repeats, dangling escapes and empty items.
    """
    if not isinstance(header, str) or not header.strip():
        raise DigestError("empty header")
    text = header.strip()
    for ch in text:
        if _is_control(ch):
            raise DigestError("control character in header")
    if expected_scheme is not None:
        scheme = expected_scheme.lower()
        if not text[: len(scheme)].lower() == scheme or (
            len(text) > len(scheme) and text[len(scheme)] not in (" ", "\t")
        ):
            raise DigestError("invalid scheme")
        text = text[len(scheme):].lstrip(" \t")
        if not text:
            raise DigestError("missing parameters")

    params = {}
    i, n = 0, len(text)
    first = True
    while i < n:
        if not first:
            # separator between params must be a single comma (+ OWS)
            if text[i] != ",":
                raise DigestError("expected comma between parameters")
            i += 1
            while i < n and text[i] in " \t":
                i += 1
            if i >= n:
                raise DigestError("trailing comma")
        first = False

        start = i
        while i < n and text[i] in _TCHAR:
            i += 1
        key = text[start:i]
        if not key:
            raise DigestError("empty parameter name")
        while i < n and text[i] in " \t":
            i += 1
        if i >= n or text[i] != "=":
            raise DigestError("missing = after parameter name")
        i += 1
        while i < n and text[i] in " \t":
            i += 1
        if i >= n:
            raise DigestError("missing parameter value")

        if text[i] == '"':
            value, i = _parse_quoted(text, i)
        else:
            vstart = i
            while i < n and text[i] in _TCHAR:
                i += 1
            value = text[vstart:i]
            if not value:
                raise DigestError("empty parameter value")
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] != ",":
            raise DigestError("invalid character in parameter")

        lkey = key.lower()
        if lkey in params:
            raise DigestError(f"duplicate parameter: {lkey}")
        params[lkey] = value
    if not params:
        raise DigestError("missing parameters")
    return params


def _parse_quoted(text, i):
    # text[i] == '"'
    n = len(text)
    i += 1
    out = []
    while i < n:
        ch = text[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch == "\\":
            if i + 1 >= n:
                raise DigestError("dangling escape in quoted string")
            nxt = text[i + 1]
            if _is_control(nxt):
                raise DigestError("control character in quoted string")
            out.append(nxt)
            i += 2
            continue
        if _is_control(ch):
            raise DigestError("control character in quoted string")
        out.append(ch)
        i += 1
    raise DigestError("unclosed quoted string")


def decode_ext_value(value):
    """Decode an RFC 5987/8187 ext-value: UTF-8'<lang>'<pct-encoded attr-chars>."""
    if not isinstance(value, str) or not value:
        raise DigestError("invalid ext-value")
    first_q = value.find("'")
    if first_q < 0:
        raise DigestError("ext-value missing charset separator")
    charset = value[:first_q]
    rest = value[first_q + 1:]
    second_q = rest.find("'")
    if second_q < 0:
        raise DigestError("ext-value missing language separator")
    language, encoded = rest[:second_q], rest[second_q + 1:]
    if charset.lower() != "utf-8":
        raise DigestError("ext-value charset must be UTF-8")
    if language and not all(c.isascii() and (c.isalnum() or c == "-") for c in language):
        raise DigestError("invalid ext-value language tag")
    if not encoded:
        raise DigestError("empty ext-value value")

    raw = bytearray()
    i, n = 0, len(encoded)
    while i < n:
        ch = encoded[i]
        if ch == "%":
            if i + 2 >= n or encoded[i + 1] not in _HEX or encoded[i + 2] not in _HEX:
                raise DigestError("invalid percent-encoding in ext-value")
            raw.append(int(encoded[i + 1: i + 3], 16))
            i += 3
        else:
            if ch not in _ATTR_CHAR:
                raise DigestError("invalid character in ext-value")
            raw.append(ord(ch))
            i += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DigestError("ext-value is not valid UTF-8") from exc


NormalizedURI = namedtuple("NormalizedURI", ["kind", "scheme", "host", "port", "path", "query"])


def _remove_dot_segments(path):
    inp = path
    out = []
    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = "/" + inp[3:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            if out:
                out.pop()
            inp = "/" + inp[4:]
        elif inp == "/..":
            if out:
                out.pop()
            inp = "/"
        elif inp in (".", ".."):
            inp = ""
        else:
            if inp.startswith("/"):
                seg_end = inp.find("/", 1)
                seg = inp if seg_end < 0 else inp[:seg_end]
                out.append(seg)
                inp = "" if seg_end < 0 else inp[seg_end:]
            else:
                seg_end = inp.find("/")
                seg = inp if seg_end < 0 else inp[:seg_end]
                out.append(seg)
                inp = "" if seg_end < 0 else inp[seg_end:]
    return "".join(out)


def normalize_uri(uri):
    """Normalize an origin-form or http(s) absolute-form URI (RFC 3986)."""
    if not isinstance(uri, str) or not uri:
        raise DigestError("invalid uri")
    if any(ch.isspace() or _is_control(ch) for ch in uri):
        raise DigestError("whitespace or control char in uri")
    if "#" in uri:
        raise DigestError("fragment not allowed in uri")

    scheme = None
    authority = None
    rest = uri
    colon = uri.find(":")
    if colon > 0 and uri[colon + 1: colon + 3] == "//":
        scheme = uri[:colon].lower()
        if scheme not in ("http", "https"):
            raise DigestError("only http and https uris are supported")
        rest = uri[colon + 3:]
        auth_end = len(rest)
        for sep in ("/", "?", "#"):
            pos = rest.find(sep)
            if pos >= 0:
                auth_end = min(auth_end, pos)
        authority, rest = rest[:auth_end], rest[auth_end:]

    if authority is not None:
        if "@" in authority:
            raise DigestError("userinfo not allowed in uri")
        host, port = _parse_authority(authority)
        if port == _DEFAULT_PORTS.get(scheme):
            port = None
    else:
        if rest.startswith("//"):
            raise DigestError("protocol-relative uri not allowed")
        host, port = None, None

    query = None
    qpos = rest.find("?")
    if qpos >= 0:
        path, query = rest[:qpos], rest[qpos + 1:]
    else:
        path = rest
    if scheme is not None and not path:
        path = "/"
    path = _remove_dot_segments(path)

    return NormalizedURI(
        kind="absolute" if scheme is not None else "origin",
        scheme=scheme,
        host=host,
        port=port,
        path=path,
        query=query,
    )


def _parse_authority(authority):
    if not authority:
        raise DigestError("empty authority in uri")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise DigestError("invalid IP-literal in uri")
        host = authority[: end + 1].lower()
        tail = authority[end + 1:]
        if tail:
            if not tail.startswith(":"):
                raise DigestError("invalid authority in uri")
            port = _parse_port(tail[1:])
        else:
            port = None
        return host, port
    if ":" in authority:
        host, _, port_s = authority.rpartition(":")
        if not host:
            raise DigestError("empty host in uri")
        return host.lower(), _parse_port(port_s)
    return authority.lower(), None


def _parse_port(port_s):
    if not port_s.isdigit():
        raise DigestError("invalid port in uri")
    port = int(port_s)
    if not 0 <= port <= 65535:
        raise DigestError("port out of range in uri")
    return port


def _origin_tuple(scheme, host):
    if host is None:
        return None
    if "[" in host:
        end = host.find("]")
        h = host[: end + 1].lower()
        tail = host[end + 1:]
        port = _parse_port(tail[1:]) if tail.startswith(":") else None
    elif ":" in host:
        h, _, port_s = host.rpartition(":")
        h = h.lower()
        port = _parse_port(port_s)
    else:
        h, port = host.lower(), None
    if port == _DEFAULT_PORTS.get(scheme):
        port = None
    return scheme, h, port


def uris_equivalent(auth_uri, request_uri, scheme="https", host=None):
    """Whether the Authorization uri denotes the same resource as the request."""
    nu = normalize_uri(auth_uri)
    nr = normalize_uri(request_uri)
    if nu.kind == "absolute":
        port = nu.port
        if port == _DEFAULT_PORTS.get(nu.scheme):
            port = None
        if nr.kind == "absolute":
            rport = nr.port
            if rport == _DEFAULT_PORTS.get(nr.scheme):
                rport = None
            origin = (nr.scheme, nr.host, rport)
        else:
            origin = _origin_tuple(scheme, host)
        if origin is None:
            raise DigestError("absolute uri requires request origin")
        if (nu.scheme, nu.host, port) != origin:
            return False
    return nu.path == nr.path and nu.query == nr.query


def uri_in_domain(request_uri, domains, scheme="https", host=None):
    """Whether the normalized request URI is protected by one domain prefix."""
    nr = normalize_uri(request_uri)
    for entry in domains:
        nd = normalize_uri(entry)
        if nd.kind == "absolute":
            if nr.kind == "absolute":
                rport = nr.port
                if rport == _DEFAULT_PORTS.get(nr.scheme):
                    rport = None
                origin = (nr.scheme, nr.host, rport)
            else:
                origin = _origin_tuple(scheme, host)
            dport = nd.port
            if dport == _DEFAULT_PORTS.get(nd.scheme):
                dport = None
            if origin != (nd.scheme, nd.host, dport):
                continue
        if not _path_prefix_match(nr.path, nd.path):
            continue
        return True
    return False


def _path_prefix_match(path, prefix):
    if prefix == "/":
        return True
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


def _quote(value):
    out = []
    for ch in str(value):
        if ch in ('"', "\\"):
            out.append("\\")
        out.append(ch)
    return '"' + "".join(out) + '"'


def format_www_authenticate(realm, nonce, domain=("/",), opaque=None, stale=None,
                            algorithm="MD5", qop=("auth",), charset_utf8=False, userhash=False):
    parts = [
        "realm=" + _quote(realm),
        'domain=' + _quote(" ".join(domain)),
        "nonce=" + _quote(nonce),
    ]
    if opaque is not None:
        parts.append("opaque=" + _quote(opaque))
    if stale is not None:
        parts.append("stale=true" if stale else "stale=false")
    parts.append("algorithm=" + algorithm)
    if qop:
        parts.append('qop="' + ",".join(qop) + '"')
    if charset_utf8:
        parts.append("charset=UTF-8")
    if userhash:
        parts.append("userhash=true")
    return "Digest " + ", ".join(parts)


def format_authentication_info(rspauth, qop=None, cnonce=None, nc=None, nextnonce=None):
    parts = []
    if nextnonce is not None:
        parts.append("nextnonce=" + _quote(nextnonce))
    if qop:
        parts.append("qop=" + qop)
        parts.append("rspauth=" + _quote(rspauth))
        parts.append("cnonce=" + _quote(cnonce))
        parts.append("nc=" + str(nc))
    else:
        parts.append("rspauth=" + _quote(rspauth))
    return ", ".join(parts)

