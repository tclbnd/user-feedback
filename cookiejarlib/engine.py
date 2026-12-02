"""Basic CookieJar prototype and case evaluator."""
from dataclasses import dataclass

from .parser import (
    CookieError,
    domain_matches,
    normalize_public_suffixes,
    parse_request_url,
    parse_set_cookie,
    path_matches,
)


@dataclass
class Cookie:
    name: str
    value: str
    domain: str
    host_only: bool
    path: str
    secure: bool
    http_only: bool
    same_site: str
    persistent: bool
    expiry_time: object
    creation_time: int

    def to_dict(self):
        return {
            "name": self.name, "value": self.value, "domain": self.domain,
            "host_only": self.host_only, "path": self.path, "secure": self.secure,
            "http_only": self.http_only, "same_site": self.same_site,
            "persistent": self.persistent, "expiry_time": self.expiry_time,
            "creation_time": self.creation_time,
        }


class CookieJar:
    """Minimal HTTP cookie jar prototype."""

    def __init__(self, public_suffixes=()):
        self.public_suffixes = normalize_public_suffixes(public_suffixes)
        self._store = {}

    def receive(self, url, set_cookie, now, api="http"):
        parsed = parse_set_cookie(set_cookie, url, now, self.public_suffixes, api=api)
        if parsed is None:
            return {"stored": False, "deleted": False, "cookie": None}
        if parsed["persistent"] and parsed["expiry_time"] is not None and parsed["expiry_time"] <= now:
            return {"stored": False, "deleted": False, "cookie": None}
        cookie = Cookie(
            name=parsed["name"], value=parsed["value"], domain=parsed["domain"],
            host_only=parsed["host_only"], path=parsed["path"], secure=parsed["secure"],
            http_only=parsed["http_only"], same_site=parsed["same_site"],
            persistent=parsed["persistent"], expiry_time=parsed["expiry_time"],
            creation_time=now,
        )
        self._store[(cookie.name, cookie.domain, cookie.path)] = cookie
        return {"stored": True, "deleted": False, "cookie": cookie.to_dict()}

    def send(self, url, now, method="GET", site_context="same-site", top_level=True, api="http"):
        scheme, req_host, req_path, _ = parse_request_url(url)
        matched = []
        for c in self._store.values():
            if c.persistent and c.expiry_time is not None and c.expiry_time <= now:
                continue
            if not domain_matches(req_host, c.domain, c.host_only):
                continue
            if not path_matches(req_path, c.path):
                continue
            if c.secure and scheme != "https":
                continue
            matched.append(c)
        header = "; ".join(f"{c.name}={c.value}" for c in matched)
        return {
            "header": header,
            "cookies": [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path} for c in matched],
        }

    def snapshot(self, now):
        items = [
            c for c in self._store.values()
            if not (c.persistent and c.expiry_time is not None and c.expiry_time <= now)
        ]
        items.sort(key=lambda c: (c.domain, c.path, c.name))
        return {"count": len(items), "cookies": [c.to_dict() for c in items]}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise CookieError("case must be a JSON object")
        operations = case.get("operations", [])
        if not isinstance(operations, list):
            raise CookieError("operations must be a list")
        jar = CookieJar(public_suffixes=case.get("public_suffixes", []))
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise CookieError("operation must be an object")
            kind = op.get("op")
            if kind == "receive":
                out = jar.receive(op.get("url"), op.get("set_cookie"), op.get("now"), api=op.get("api", "http"))
            elif kind == "send":
                out = jar.send(
                    op.get("url"), op.get("now"), method=op.get("method", "GET"),
                    site_context=op.get("site_context", "same-site"),
                    top_level=op.get("top_level", True), api=op.get("api", "http"),
                )
            elif kind == "snapshot":
                out = jar.snapshot(op.get("now"))
            else:
                raise CookieError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CookieError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
