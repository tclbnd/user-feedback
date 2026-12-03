"""RFC 7239 proxy header parsing and node normalization routines.

Zero-dependency implementation (stdlib ``ipaddress`` only) covering:

* RFC 7239 ``Forwarded`` quoted-parameter lexing, header merging and
  case-insensitive parameter names with duplicate detection.
* Node identifier normalization for ``for`` / ``by`` and ``X-Forwarded-For``:
  IPv4, bracketed IPv6, ports, ``unknown`` and ``_obfuscated`` identifiers.
* ``proto`` and ``host`` validation (ports, IPv6 literals, hostnames).
"""
import ipaddress
import re

# RFC 7230 tchar set (parameter names, token values and obfuscated ids).
TCHARS = frozenset(
    "!#$%&'*+-.^_`|~"
    "0123456789"
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
)
OBF_RE = re.compile(r"^_[A-Za-z0-9._-]+$")
LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class ForwardError(ValueError):
    """Error raised when proxy headers cannot be parsed."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def text_is_ows(ch):
    return ch in (" ", "\t")


def _is_port_literal(text):
    """Numeric port: digits only, no leading zeros, 1..65535."""
    if not text or not text.isascii() or not text.isdigit():
        return False
    if len(text) > 1 and text[0] == "0":
        return False
    return 1 <= int(text) <= 65535


def _parse_ipv4_literal(text):
    if "." not in text:
        return False
    parts = text.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part or not part.isascii() or not part.isdigit():
            return False
        if len(part) > 1 and part[0] == "0":
            return False
        if int(part) > 255:
            return False
    return True


def _parse_ipv6_literal(text):
    """Return compressed lowercase IPv6 string, or None if not a literal."""
    try:
        return str(ipaddress.IPv6Address(text))
    except (ValueError, ipaddress.AddressValueError):
        return None


def _parse_ipv4_address(text):
    try:
        return str(ipaddress.IPv4Address(text))
    except (ValueError, ipaddress.AddressValueError):
        return None


def _looks_like_ip(text):
    """Heuristic: value resembles an IP literal but failed strict parsing."""
    if ":" in text:
        return True
    if text.count(".") == 3 and all(p.isdigit() for p in text.split(".") if p):
        return True
    return False


def _node_dict(kind, ip, identifier, port):
    return {"ip": ip, "identifier": identifier, "kind": kind, "port": port}


def parse_node(raw, was_quoted=True, in_forwarded=True, err_ip="INVALID_IP"):
    """Parse a node identifier used in ``Forwarded`` or ``X-Forwarded-For``.

    ``was_quoted`` records whether the header field used a quoted-string,
    which is mandatory whenever the value contains ``:`` or ``[`` inside a
    ``Forwarded`` header.
    """
    if not isinstance(raw, str):
        raise ForwardError("MALFORMED_NODE", "node identifier must be a string")
    s = raw.strip()
    if not s:
        raise ForwardError(err_ip, "empty node identifier")

    if in_forwarded and ((":" in s) or ("[" in s) or ("]" in s)) and not was_quoted:
        raise ForwardError(
            "MALFORMED_NODE",
            "node containing ':' or '[' must be double-quoted in Forwarded: %r" % raw,
        )

    # -- bracketed IPv6 (possibly with port) --------------------------------
    if s.startswith("["):
        close = s.find("]")
        if close == -1:
            raise ForwardError("MALFORMED_NODE", "unclosed IPv6 bracket: %r" % raw)
        inner = s[1:close]
        tail = s[close + 1:]
        norm = _parse_ipv6_literal(inner)
        if norm is None:
            raise ForwardError(err_ip, "malformed IPv6 literal: %r" % inner)
        if tail == "":
            return _node_dict("ipv6", norm, "[%s]" % norm, None)
        if not tail.startswith(":") or tail == ":":
            raise ForwardError("MALFORMED_NODE", "garbage after IPv6 bracket: %r" % raw)
        port_text = tail[1:]
        if _is_port_literal(port_text):
            port = int(port_text)
        elif in_forwarded and OBF_RE.match(port_text):
            port = port_text
        else:
            raise ForwardError("MALFORMED_NODE", "invalid port: %r" % port_text)
        return _node_dict("ipv6", norm, "[%s]:%s" % (norm, port), port)

    if "]" in s:
        raise ForwardError("MALFORMED_NODE", "stray ']' in node: %r" % raw)

    # -- host:port / obfuscated:port forms ----------------------------------
    if ":" in s:
        host_part, _, port_text = s.rpartition(":")
        if not host_part:
            raise ForwardError("MALFORMED_NODE", "missing host before port: %r" % raw)
        # A bare (unbracketed) IPv6 literal is legal in XFF / direct peers
        # but forbidden in Forwarded (which requires brackets and quoting).
        if not in_forwarded and _parse_ipv6_literal(s) is not None:
            norm = _parse_ipv6_literal(s)
            return _node_dict("ipv6", norm, norm, None)
        if _parse_ipv4_literal(host_part):
            ip = _parse_ipv4_address(host_part)
            if not _is_port_literal(port_text):
                raise ForwardError("MALFORMED_NODE", "invalid port: %r" % port_text)
            return _node_dict("ipv4", ip, "%s:%s" % (ip, port_text), int(port_text))
        if host_part == "unknown":
            raise ForwardError("MALFORMED_NODE", "'unknown' must not carry a port")
        if OBF_RE.match(host_part):
            if _is_port_literal(port_text):
                port = int(port_text)
            elif OBF_RE.match(port_text):
                port = port_text
            else:
                raise ForwardError("MALFORMED_NODE", "invalid obfuscated port: %r" % port_text)
            return _node_dict("obfuscated", None, "%s:%s" % (host_part, port), port)
        # Bare (unbracketed) IPv6 or otherwise invalid host.
        raise ForwardError(err_ip, "IPv6 must be bracketed: %r" % raw)

    # -- bare identifiers ----------------------------------------------------
    low = s.lower()
    if low == "unknown":
        return _node_dict("unknown", None, "unknown", None)
    if OBF_RE.match(s):
        return _node_dict("obfuscated", None, s, None)
    if _parse_ipv4_literal(s):
        ip = _parse_ipv4_address(s)
        if ip is None:
            raise ForwardError(err_ip, "malformed IPv4 literal: %r" % s)
        return _node_dict("ipv4", ip, ip, None)
    if _looks_like_ip(s):
        raise ForwardError(err_ip, "malformed IP literal: %r" % raw)
    raise ForwardError("MALFORMED_NODE", "unrecognized node identifier: %r" % raw)


def parse_peer(peer):
    """Parse the direct transport peer; every failure maps to INVALID_PEER."""
    try:
        return parse_node(peer, was_quoted=False, in_forwarded=False,
                          err_ip="INVALID_PEER")
    except ForwardError as exc:
        if exc.code == "INVALID_PEER":
            raise
        raise ForwardError("INVALID_PEER", str(exc)) from None


# ---------------------------------------------------------------------------
# proto / host validation
# ---------------------------------------------------------------------------
def validate_proto(raw):
    if not isinstance(raw, str):
        raise ForwardError("INVALID_PROTO", "proto must be a string")
    value = raw.strip().lower()
    if value not in ("http", "https"):
        raise ForwardError("INVALID_PROTO", "unsupported proto: %r" % raw)
    return value


def _validate_hostname(host):
    if not host or len(host) > 253:
        raise ForwardError("INVALID_HOST", "hostname length out of range: %r" % host)
    labels = host.split(".")
    for label in labels:
        if not label or len(label) > 63 or not LABEL_RE.match(label):
            raise ForwardError("INVALID_HOST", "invalid hostname label: %r" % host)
    tld = labels[-1]
    if tld.isdigit():
        # A numeric final label is only acceptable as a full IPv4 literal,
        # which is handled before reaching this helper.
        raise ForwardError("INVALID_HOST", "numeric TLD is not a valid hostname: %r" % host)
    return host.lower()


def validate_host(raw):
    if not isinstance(raw, str):
        raise ForwardError("INVALID_HOST", "host must be a string")
    s = raw.strip()
    if not s:
        raise ForwardError("INVALID_HOST", "empty host")

    # Split off an optional port.
    if s.startswith("["):
        close = s.find("]")
        if close == -1:
            raise ForwardError("INVALID_HOST", "unclosed IPv6 bracket in host: %r" % raw)
        host_part = s[:close + 1]
        tail = s[close + 1:]
        port = None
        if tail:
            if not tail.startswith(":") or not _is_port_literal(tail[1:]):
                raise ForwardError("INVALID_HOST", "invalid host port: %r" % raw)
            port = int(tail[1:])
        norm = _parse_ipv6_literal(host_part[1:-1])
        if norm is None:
            raise ForwardError("INVALID_HOST", "malformed IPv6 host literal: %r" % raw)
        ident = "[%s]" % norm
        return ident if port is None else "%s:%d" % (ident, port)

    if ":" in s:
        host_part, _, port_text = s.rpartition(":")
        if not _is_port_literal(port_text):
            raise ForwardError("INVALID_HOST", "invalid host port: %r" % raw)
        port = int(port_text)
    else:
        host_part, port = s, None

    if _parse_ipv4_literal(host_part):
        ip = _parse_ipv4_address(host_part)
        if ip is None:
            raise ForwardError("INVALID_HOST", "malformed IPv4 host literal: %r" % raw)
        return ip if port is None else "%s:%d" % (ip, port)

    name = _validate_hostname(host_part)
    return name if port is None else "%s:%d" % (name, port)


# ---------------------------------------------------------------------------
# RFC 7239 Forwarded lexical parsing
# ---------------------------------------------------------------------------
def _read_quoted(text, start):
    """Read a quoted-string starting at the opening quote.

    Returns ``(value, next_index)`` with backslash escapes resolved.
    """
    n = len(text)
    i = start + 1
    out = []
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                raise ForwardError("MALFORMED_FORWARDED", "dangling escape in quoted string")
            nxt = text[i + 1]
            if ord(nxt) < 0x20 or nxt == "\x7f":
                raise ForwardError("MALFORMED_FORWARDED", "escaped control character")
            out.append(nxt)
            i += 2
            continue
        if ch == '"':
            return "".join(out), i + 1
        if ord(ch) < 0x20 or ch == "\x7f":
            raise ForwardError("MALFORMED_FORWARDED", "control character in quoted string")
        out.append(ch)
        i += 1
    raise ForwardError("MALFORMED_FORWARDED", "unterminated quoted string")


def _tokenize_forwarded(raw):
    """Split one raw Forwarded header value into elements/parameters.

    Returns a list of elements, each a list of
    ``(name, value, was_quoted)`` tuples.  Splitting on ``,`` and ``;``
    respects double-quoted strings and backslash escapes.
    """
    if not isinstance(raw, str):
        raise ForwardError("MALFORMED_FORWARDED", "Forwarded value must be a string")
    n = len(raw)
    elements = []
    params = []
    i = 0
    element_seen = False  # any non-OWS content in the current element
    while i < n:
        while i < n and text_is_ows(raw[i]):  # skip optional whitespace
            i += 1
        if i >= n:
            break
        ch = raw[i]
        if ch == ",":
            if not element_seen:
                raise ForwardError("MALFORMED_FORWARDED", "empty Forwarded element")
            if not raw[i + 1:].strip():
                raise ForwardError("MALFORMED_FORWARDED", "trailing comma in Forwarded")
            elements.append(params)
            params = []
            element_seen = False
            i += 1
            continue
        if ch == ";":
            if not element_seen:
                raise ForwardError("MALFORMED_FORWARDED", "empty Forwarded parameter")
            if not raw[i + 1:].strip():
                raise ForwardError("MALFORMED_FORWARDED", "trailing semicolon in Forwarded")
            i += 1
            while i < n and text_is_ows(raw[i]):
                i += 1
            continue

        # Parameter name: 1*tchar
        start = i
        while i < n and raw[i] in TCHARS:
            i += 1
        name = raw[start:i]
        if not name:
            raise ForwardError(
                "MALFORMED_FORWARDED",
                "invalid parameter name at %r" % raw[start:start + 8],
            )
        while i < n and text_is_ows(raw[i]):
            i += 1
        if i >= n or raw[i] != "=":
            raise ForwardError("MALFORMED_FORWARDED", "parameter %r missing '='" % name)
        i += 1
        while i < n and text_is_ows(raw[i]):
            i += 1
        if i >= n:
            raise ForwardError("MALFORMED_FORWARDED", "parameter %r missing value" % name)

        if raw[i] == '"':
            value, i = _read_quoted(raw, i)
            was_quoted = True
            while i < n and text_is_ows(raw[i]):
                i += 1
        else:
            start = i
            while i < n and raw[i] in TCHARS:
                i += 1
            value = raw[start:i]
            if not value:
                raise ForwardError("MALFORMED_FORWARDED", "parameter %r has empty value" % name)
            while i < n and text_is_ows(raw[i]):
                i += 1
            was_quoted = False

        # The next character must terminate this parameter.
        if i < n and raw[i] not in (",", ";"):
            raise ForwardError("MALFORMED_FORWARDED", "trailing junk after parameter %r" % name)

        params.append((name, value, was_quoted))
        element_seen = True

    if element_seen:
        elements.append(params)
    return elements


def parse_forwarded(header_values):
    """Parse and merge one or more Forwarded header values (in order)."""
    if isinstance(header_values, str):
        header_values = [header_values]
    elements = []
    for raw in header_values:
        if not isinstance(raw, str) or not raw.strip():
            raise ForwardError("MALFORMED_FORWARDED", "empty Forwarded header value")
        for params in _tokenize_forwarded(raw):
            entry = {"for": None, "by": None, "proto": None, "host": None}
            seen = set()
            for name, value, was_quoted in params:
                key = name.lower()
                if key in seen:
                    raise ForwardError(
                        "DUPLICATE_PARAM",
                        "duplicate parameter %r in Forwarded element" % name,
                    )
                seen.add(key)
                if key == "for":
                    entry["for"] = parse_node(value, was_quoted=was_quoted)
                elif key == "by":
                    entry["by"] = parse_node(value, was_quoted=was_quoted)
                elif key == "proto":
                    entry["proto"] = validate_proto(value)
                elif key == "host":
                    entry["host"] = validate_host(value)
                # Unknown extension parameters (e.g. "note", "zone") are
                # tolerated per RFC 7239 section 4.
            elements.append(entry)
    return elements


def parse_xff(header_values):
    """Parse X-Forwarded-For header values into normalized IP node dicts.

    X-Forwarded-For only carries IP literals (with optional ports); the
    ``unknown`` and ``_obfuscated`` identifiers are RFC 7239-only concepts.
    """
    if isinstance(header_values, str):
        header_values = [header_values]
    nodes = []
    for raw in header_values:
        if not isinstance(raw, str):
            raise ForwardError("INVALID_IP", "X-Forwarded-For value must be a string")
        for part in raw.split(","):
            token = part.strip()
            if not token:
                raise ForwardError("INVALID_IP", "empty X-Forwarded-For entry")
            node = parse_node(token, was_quoted=False, in_forwarded=False)
            if node["kind"] not in ("ipv4", "ipv6"):
                raise ForwardError(
                    "INVALID_IP",
                    "X-Forwarded-For entries must be IP literals: %r" % token,
                )
            nodes.append(node)
    return nodes