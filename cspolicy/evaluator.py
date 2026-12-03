"""W3C CSP3 multi-policy evaluator.

Implements directive fallback chains, source-expression matching (including
secure scheme upgrades, wildcard hosts, ports, and paths), nonce/hash
validation, ``'strict-dynamic'`` trust propagation, and enforce /
report-only multi-policy logical intersection.
"""
import base64
import hashlib
import re

from .parser import (
    CSPError,
    DEFAULT_PORTS,
    NETWORK_SCHEMES,
    parse_origin,
    parse_policies,
    parse_url,
)

FALLBACK_CHAINS = {
    "script-src-elem": ["script-src-elem", "script-src", "default-src"],
    "script-src-attr": ["script-src-attr", "script-src", "default-src"],
    "script-src": ["script-src", "default-src"],
    "style-src-elem": ["style-src-elem", "style-src", "default-src"],
    "style-src-attr": ["style-src-attr", "style-src", "default-src"],
    "style-src": ["style-src", "default-src"],
    "img-src": ["img-src", "default-src"],
    "connect-src": ["connect-src", "default-src"],
    "font-src": ["font-src", "default-src"],
    "media-src": ["media-src", "default-src"],
    "object-src": ["object-src", "default-src"],
    "child-src": ["child-src", "default-src"],
    "frame-src": ["frame-src", "child-src", "default-src"],
    "worker-src": ["worker-src", "child-src", "script-src", "default-src"],
    "default-src": ["default-src"],
    # These directives NEVER fall back to default-src.
    "base-uri": ["base-uri"],
    "form-action": ["form-action"],
    "frame-ancestors": ["frame-ancestors"],
}
KNOWN_DIRECTIVES = frozenset(FALLBACK_CHAINS)

_NONCE_TOKEN_RE = re.compile(r"^'nonce-([A-Za-z0-9+/=_-]+)'$")
_HASH_TOKEN_RE = re.compile(r"^'(sha256|sha384|sha512)-([A-Za-z0-9+/=_-]+)'$")
_SCHEME_SOURCE_RE = re.compile(r"^([a-z][a-z0-9+.-]*):$")
_UPGRADES = {"http": "https", "ws": "wss"}
_STRICT_DYNAMIC_DIRECTIVES = frozenset({"script-src", "script-src-elem"})
_HASH_ALGORITHMS = ("sha256", "sha384", "sha512")


def resolve_effective_directive(policy_directives, directive):
    """Return the first directive of the fallback chain present in the policy."""
    chain = FALLBACK_CHAINS.get(directive.lower())
    if chain is None:
        return None
    for name in chain:
        if name in policy_directives:
            return name
    return None


def _scheme_matches(expr_scheme, target_scheme):
    """Scheme equality plus secure upgrades (http->https, ws->wss)."""
    if target_scheme == expr_scheme:
        return True
    return _UPGRADES.get(expr_scheme) == target_scheme


def _self_matches(target, doc_origin):
    """'self': same origin, or a secure scheme upgrade for the same host."""
    if target["host"] is None or target["host"] != doc_origin["host"]:
        return False
    if target["scheme"] == doc_origin["scheme"]:
        return target["port"] == doc_origin["port"]
    if _UPGRADES.get(doc_origin["scheme"]) == target["scheme"]:
        default_upgrade = (
            doc_origin["port"] == DEFAULT_PORTS[doc_origin["scheme"]]
            and target["port"] == DEFAULT_PORTS[target["scheme"]]
        )
        return default_upgrade or doc_origin["port"] == target["port"]
    return False


def _host_source_matches(expr, target, doc_origin):
    rest = expr
    scheme = None
    if "://" in rest:
        scheme, rest = rest.split("://", 1)
    if "/" in rest:
        hostport, path = rest.split("/", 1)
        path = "/" + path
    else:
        hostport, path = rest, None
    if ":" in hostport:
        host_pat, port_pat = hostport.rsplit(":", 1)
    else:
        host_pat, port_pat = hostport, None

    # Scheme: explicit, else inherited from the document origin; either way
    # only a secure upgrade (http->https, ws->wss) is permitted.
    effective_scheme = scheme if scheme is not None else doc_origin["scheme"]
    if not _scheme_matches(effective_scheme, target["scheme"]):
        return False

    # Host: "*.example.com" matches subdomains only, never the bare domain.
    t_host = target["host"]
    if not t_host:
        return False
    if host_pat == "*":
        pass
    elif host_pat.startswith("*."):
        if not t_host.endswith("." + host_pat[2:]):
            return False
    elif t_host != host_pat:
        return False

    # Port: ":*" any, ":N" exact, omitted requires the target scheme's
    # default port.
    if port_pat is None:
        if target["port"] != DEFAULT_PORTS.get(target["scheme"]):
            return False
    elif port_pat != "*":
        if not port_pat.isdigit() or target["port"] != int(port_pat):
            return False

    # Path (case-sensitive): omitted matches any, trailing "/" is a prefix
    # match, otherwise exact equality.
    if path is None:
        return True
    t_path = target["path"] or "/"
    if path.endswith("/"):
        return t_path.startswith(path)
    return t_path == path


def source_matches(expr, target, doc_origin):
    """Match one source expression against a parsed target URL."""
    e = expr.strip()
    if e == "'none'":
        return False
    if e == "*":
        return target["scheme"] in NETWORK_SCHEMES
    if e == "'self'":
        return _self_matches(target, doc_origin)
    if e.startswith("'"):
        # Other keywords, nonces, and hashes never match a URL.
        return False
    m = _SCHEME_SOURCE_RE.match(e)
    if m:
        return _scheme_matches(m.group(1), target["scheme"])
    return _host_source_matches(e, target, doc_origin)


def _nonce_values(sources):
    return {
        m.group(1)
        for m in (_NONCE_TOKEN_RE.match(s) for s in sources)
        if m
    }


def _hash_values(sources):
    return {s[1:-1] for s in sources if _HASH_TOKEN_RE.match(s)}


def _is_script_or_style(directive):
    return directive.startswith("script-src") or directive.startswith("style-src")


def _request_hashes(req):
    hashes = set(req.get("hashes") or [])
    content = req.get("content")
    if isinstance(content, str):
        data = content.encode("utf-8")
        for algo in _HASH_ALGORITHMS:
            digest = base64.b64encode(hashlib.new(algo, data).digest()).decode("ascii")
            hashes.add(algo + "-" + digest)
    return hashes


def _policy_check(pol, req, origin, target):
    """Check one policy against one request.

    Returns ``None`` when the policy imposes no restriction on the request's
    directive, otherwise ``(allowed, effective_directive, strict_dynamic_active)``.
    """
    directives = pol["directives"]
    eff = resolve_effective_directive(directives, req["directive"])
    if eff is None:
        return None
    sources = directives[eff]
    # 'none' is an exclusive denial whenever it appears in the source list.
    if "'none'" in sources:
        return False, eff, False
    sd_active = (
        req["directive"] in _STRICT_DYNAMIC_DIRECTIVES
        and "'strict-dynamic'" in sources
    )
    nonces = _nonce_values(sources)
    hashes = _hash_values(sources)
    if _is_script_or_style(req["directive"]):
        nonce = req.get("nonce")
        if nonce and nonce in nonces:
            return True, eff, sd_active
        if _request_hashes(req) & hashes:
            return True, eff, sd_active
    if sd_active:
        # Host sources, scheme sources, '*', 'self', and 'unsafe-inline' are
        # all ignored; only nonce/hash (above) or a non-parser-inserted
        # dynamically injected script is allowed.
        allowed = not req["inline"] and not req["parser_inserted"]
        return allowed, eff, True
    if req["inline"]:
        # A valid nonce/hash token in the source list disables 'unsafe-inline'.
        allowed = "'unsafe-inline'" in sources and not nonces and not hashes
        return allowed, eff, False
    allowed = any(source_matches(s, target, origin) for s in sources)
    return allowed, eff, False


def _validate_requests(requests):
    if not isinstance(requests, list) or not requests:
        raise CSPError("requests must be a non-empty list")
    seen = set()
    out = []
    for req in requests:
        if not isinstance(req, dict):
            raise CSPError("request must be an object")
        rid = req.get("id")
        if not isinstance(rid, str) or not rid or rid in seen:
            raise CSPError("request id must be a unique non-empty string")
        seen.add(rid)
        directive = req.get("directive")
        if not isinstance(directive, str) or directive.lower() not in KNOWN_DIRECTIVES:
            raise CSPError(f"unknown directive: {directive!r}")
        inline = req.get("inline", False)
        parser_inserted = req.get("parser_inserted", True)
        if not isinstance(inline, bool) or not isinstance(parser_inserted, bool):
            raise CSPError("inline and parser_inserted must be booleans")
        nonce = req.get("nonce")
        if nonce is not None and not isinstance(nonce, str):
            raise CSPError("nonce must be a string or null")
        hashes = req.get("hashes")
        if hashes is not None and (
            not isinstance(hashes, list)
            or not all(isinstance(h, str) for h in hashes)
        ):
            raise CSPError("hashes must be a list of strings")
        content = req.get("content")
        if content is not None and not isinstance(content, str):
            raise CSPError("content must be a string or null")
        url = req.get("url")
        if not inline and not isinstance(url, str):
            raise CSPError("url is required when inline is false")
        if inline and url is not None and not isinstance(url, str):
            raise CSPError("url must be a string or null")
        out.append({
            "id": rid,
            "directive": directive.lower(),
            "inline": inline,
            "parser_inserted": parser_inserted,
            "nonce": nonce,
            "hashes": hashes,
            "content": content,
            "url": url,
        })
    return out


def evaluate_resource(document_origin, policies, requests):
    """Evaluate requests against the logical intersection of all policies."""
    origin = parse_origin(document_origin)
    pols = parse_policies(policies)
    reqs = _validate_requests(requests)
    decisions = []
    for req in reqs:
        target = None if req["inline"] else parse_url(req["url"], origin)
        violations = []
        for pol in pols:
            res = _policy_check(pol, req, origin, target)
            if res is None:
                continue
            allowed, eff, sd_active = res
            if not allowed:
                violations.append({
                    "policy_index": pol["index"],
                    "disposition": pol["disposition"],
                    "effective_directive": eff,
                    "strict_dynamic_active": sd_active,
                })
        enforced = [v["policy_index"] for v in violations if v["disposition"] == "enforce"]
        report_only = [
            v["policy_index"] for v in violations if v["disposition"] == "report-only"
        ]
        blocked = bool(enforced)
        decisions.append({
            "id": req["id"],
            "directive": req["directive"],
            "allowed": not blocked,
            "blocked": blocked,
            "enforced_violations": enforced,
            "report_only_violations": report_only,
            "violations": violations,
        })
    return {"policy_count": len(pols), "decisions": decisions}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CSPError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise CSPError("operation must be an object")
            k = op.get("op")
            if k == "parse":
                out = {"policies": parse_policies(op.get("policies"))}
            elif k == "evaluate":
                out = evaluate_resource(op.get("document_origin"), op.get("policies"), op.get("requests"))
            else:
                raise CSPError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CSPError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
