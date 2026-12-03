"""W3C CSP3 policy, origin, and URL parsing.

Implements multi-policy expansion (comma-separated headers and arrays),
first-occurrence-wins duplicate directive handling, source-expression
normalization, and strict origin/URL validation.
"""
import re
from urllib.parse import urlsplit


class CSPError(ValueError):
    """Raised when an input case, origin, policy list, or request is invalid."""


DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}
NETWORK_SCHEMES = frozenset({"http", "https", "ws", "wss"})
ORIGIN_SCHEMES = frozenset({"http", "https", "ws", "wss"})
VALID_DISPOSITIONS = frozenset({"enforce", "report-only"})

_KEYWORDS = frozenset({
    "'none'",
    "'self'",
    "'unsafe-inline'",
    "'unsafe-eval'",
    "'unsafe-hashes'",
    "'strict-dynamic'",
    "'report-sample'",
    "'unsafe-allow-redirects'",
})
_NONCE_RE = re.compile(r"^'nonce-([A-Za-z0-9+/=_-]+)'$", re.IGNORECASE)
_HASH_RE = re.compile(r"^'(sha256|sha384|sha512)-([A-Za-z0-9+/=_-]+)'$", re.IGNORECASE)
_SCHEME_SOURCE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:$")


def _safe_port(parts, what):
    try:
        port = parts.port
    except ValueError as exc:
        raise CSPError(f"{what} has an invalid port: {exc}") from exc
    if port is not None and not 1 <= port <= 65535:
        raise CSPError(f"{what} port out of range (1..65535)")
    return port


def parse_origin(origin):
    """Parse and validate a document origin ``scheme://host[:port]``."""
    if not isinstance(origin, str) or "://" not in origin:
        raise CSPError("document_origin must be a valid origin URL")
    u = urlsplit(origin)
    scheme = u.scheme.lower()
    if scheme not in ORIGIN_SCHEMES:
        raise CSPError("document_origin scheme must be http, https, ws, or wss")
    if not u.hostname:
        raise CSPError("document_origin must include a host")
    if u.path or u.query or u.fragment:
        raise CSPError("document_origin must not include a path, query, or fragment")
    port = _safe_port(u, "document_origin")
    return {
        "scheme": scheme,
        "host": u.hostname.lower(),
        "port": port if port is not None else DEFAULT_PORTS[scheme],
    }


def parse_url(url, doc_origin=None):
    """Parse an absolute URL or a rooted path resolved against ``doc_origin``.

    Returns ``{"scheme", "host", "port", "path"}``; the path ignores any
    ``?query`` / ``#fragment`` and defaults to ``"/"`` for network URLs.
    Non-network schemes (``data:``, ``blob:``, ...) yield ``host``/``port``
    of ``None``.
    """
    if not isinstance(url, str) or not url:
        raise CSPError("url must be a non-empty string")
    if url.startswith("/"):
        if doc_origin is None:
            raise CSPError("rooted path url requires a document origin")
        path = url.split("?", 1)[0].split("#", 1)[0]
        return {
            "scheme": doc_origin["scheme"],
            "host": doc_origin["host"],
            "port": doc_origin["port"],
            "path": path or "/",
        }
    u = urlsplit(url)
    scheme = u.scheme.lower()
    if not scheme:
        raise CSPError("url must be an absolute URL or a rooted path")
    if scheme in DEFAULT_PORTS:
        if not u.hostname:
            raise CSPError("network url must include a host")
        port = _safe_port(u, "url")
        return {
            "scheme": scheme,
            "host": u.hostname.lower(),
            "port": port if port is not None else DEFAULT_PORTS[scheme],
            "path": u.path or "/",
        }
    # Non-network scheme such as data:, blob:, javascript:, filesystem:
    return {"scheme": scheme, "host": None, "port": None, "path": u.path or "/"}


def normalize_source(token):
    """Normalize a single source expression token.

    Keywords are lowercased; ``'nonce-...'`` / ``'sha256/384/512-...'`` keep
    their value's case while lowercasing the keyword/algorithm prefix; scheme
    sources are lowercased; host sources lowercase scheme and host while
    preserving path case.
    """
    low = token.lower()
    if low in _KEYWORDS:
        return low
    m = _NONCE_RE.match(token)
    if m:
        return "'nonce-" + m.group(1) + "'"
    m = _HASH_RE.match(token)
    if m:
        return "'" + m.group(1).lower() + "-" + m.group(2) + "'"
    if _SCHEME_SOURCE_RE.match(token):
        return low
    # Host source: lowercase scheme and host:port, preserve path case.
    rest = token
    scheme = None
    if "://" in rest:
        scheme, rest = rest.split("://", 1)
        scheme = scheme.lower()
    if "/" in rest:
        hostport, path = rest.split("/", 1)
        path = "/" + path
    else:
        hostport, path = rest, ""
    return (scheme + "://" if scheme is not None else "") + hostport.lower() + path


def parse_policy(header):
    """Parse one serialized policy into ``{directive_name: [sources...]}``.

    Directive names are case-insensitive (lowercased); a duplicated directive
    name keeps only its first occurrence and ignores later ones.
    """
    if not isinstance(header, str):
        raise CSPError("policy header must be a string")
    directives = {}
    for seg in header.split(";"):
        parts = seg.strip().split()
        if not parts:
            continue
        name = parts[0].lower()
        if name in directives:
            continue  # first occurrence wins; ignore subsequent duplicates
        directives[name] = [normalize_source(tok) for tok in parts[1:]]
    return directives


def parse_policies(policies):
    """Expand a policy spec into an ordered list of policy records.

    Accepts a comma-separated header string or a list of strings / objects
    ``{"header": str, "disposition"?: "enforce" | "report-only"}``. Every
    string (including object headers) is split on commas into separate
    policies; object policies inherit their ``disposition``.
    """
    if isinstance(policies, str):
        entries = [(policies, "enforce")]
    elif isinstance(policies, list):
        entries = []
        for item in policies:
            if isinstance(item, str):
                entries.append((item, "enforce"))
            elif isinstance(item, dict) and isinstance(item.get("header"), str):
                disp = item.get("disposition", "enforce")
                if not isinstance(disp, str) or disp.lower() not in VALID_DISPOSITIONS:
                    raise CSPError("disposition must be 'enforce' or 'report-only'")
                entries.append((item["header"], disp.lower()))
            else:
                raise CSPError("invalid policy entry")
    else:
        raise CSPError("policies must be a string or list")
    out = []
    for text, disp in entries:
        for piece in text.split(","):
            if piece.strip():
                out.append({
                    "index": len(out),
                    "disposition": disp,
                    "directives": parse_policy(piece),
                })
    return out
