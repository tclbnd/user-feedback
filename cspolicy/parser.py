"""Basic CSP policy and URL parser prototype."""
from urllib.parse import urlsplit


class CSPError(ValueError):
    """Raised when an input case, origin, policy list, or request is invalid."""


def parse_origin(origin):
    if not isinstance(origin, str) or "://" not in origin:
        raise CSPError("document_origin must be a valid origin URL")
    u = urlsplit(origin)
    default_ports = {"http": 80, "https": 443, "ws": 80, "wss": 443}
    scheme = u.scheme.lower()
    return {"scheme": scheme, "host": (u.hostname or "").lower(), "port": u.port or default_ports.get(scheme)}


def parse_url(url, doc_origin=None):
    if not isinstance(url, str) or not url:
        raise CSPError("url must be a non-empty string")
    if url.startswith("/") and doc_origin is not None:
        return {"scheme": doc_origin["scheme"], "host": doc_origin["host"], "port": doc_origin["port"], "path": url.split("?", 1)[0].split("#", 1)[0]}
    u = urlsplit(url)
    default_ports = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}
    scheme = u.scheme.lower()
    return {"scheme": scheme, "host": u.hostname.lower() if u.hostname else None, "port": u.port or default_ports.get(scheme), "path": u.path or "/"}


def parse_policy(header):
    if not isinstance(header, str):
        raise CSPError("policy header must be a string")
    directives = {}
    for seg in header.split(";"):
        parts = seg.strip().split()
        if not parts:
            continue
        directives[parts[0].lower()] = parts[1:]
    return directives


def parse_policies(policies):
    if isinstance(policies, str):
        raw = [policies]
    elif isinstance(policies, list):
        raw = policies
    else:
        raise CSPError("policies must be a string or list")
    out = []
    for item in raw:
        if isinstance(item, str):
            text, disp = item, "enforce"
        elif isinstance(item, dict) and isinstance(item.get("header"), str):
            text, disp = item["header"], item.get("disposition", "enforce")
        else:
            raise CSPError("invalid policy entry")
        if text.strip():
            out.append({"index": len(out), "disposition": disp, "directives": parse_policy(text)})
    return out
