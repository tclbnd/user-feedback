"""Stateful RFC 6265bis CookieJar and JSON case evaluator."""
from dataclasses import dataclass, field
from typing import Optional

from .parser import (
    CookieError,
    domain_matches,
    normalize_public_suffixes,
    parse_request_url,
    parse_set_cookie,
    path_matches,
)

_VALID_API = ("http", "script")
_VALID_SITE_CONTEXTS = ("same-site", "cross-site")


def _validate_now(now):
    # bool is a subclass of int but must not be accepted as a timestamp.
    if isinstance(now, bool) or not isinstance(now, int) or now < 0:
        raise CookieError("now must be a non-negative integer")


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
    expiry_time: Optional[int]
    creation_time: int
    # Monotonic insertion sequence used as the final send-order tie-break;
    # preserved together with creation_time when a cookie is overwritten.
    seq: int = field(default=0, compare=False)

    def to_dict(self):
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "host_only": self.host_only,
            "path": self.path,
            "secure": self.secure,
            "http_only": self.http_only,
            "same_site": self.same_site,
            "persistent": self.persistent,
            "expiry_time": self.expiry_time,
            "creation_time": self.creation_time,
        }

    def is_expired(self, now):
        return self.persistent and self.expiry_time is not None and self.expiry_time <= now


class CookieJar:
    """Stateful RFC 6265bis cookie store with security isolation."""

    def __init__(self, public_suffixes=()):
        self.public_suffixes = normalize_public_suffixes(public_suffixes)
        # Uniqueness key: (name, domain, path) -> Cookie.
        self._store = {}
        self._seq_counter = 0

    # ------------------------------------------------------------------ receive
    def receive(self, url, set_cookie, now, api="http"):
        _validate_now(now)
        if api not in _VALID_API:
            raise CookieError(f"invalid api: {api!r}")

        candidate = parse_set_cookie(
            set_cookie, url, now, self.public_suffixes, api=api
        )
        if candidate is None:
            # Protocol-level rejection: the individual Set-Cookie is ignored
            # and does not fail the surrounding case.
            return {"stored": False, "deleted": False, "cookie": None}

        key = (candidate["name"], candidate["domain"], candidate["path"])
        existing = self._store.get(key)
        scheme = candidate.get("scheme") or parse_request_url(url)[0]

        # HttpOnly isolation for script contexts: document.cookie cannot
        # create an HttpOnly cookie nor overwrite/delete an existing one.
        if api == "script":
            if candidate["http_only"]:
                return {"stored": False, "deleted": False, "cookie": None}
            if existing is not None and existing.http_only:
                return {"stored": False, "deleted": False, "cookie": None}

        # Secure-origin overwrite protection: a non-HTTPS origin may neither
        # set a Secure cookie nor overwrite/delete an existing Secure cookie.
        if scheme != "https":
            if candidate["secure"]:
                return {"stored": False, "deleted": False, "cookie": None}
            if existing is not None and existing.secure:
                return {"stored": False, "deleted": False, "cookie": None}

        # An already-expired receipt is a deletion instruction for the exact
        # (name, domain, path) entry.
        if candidate["persistent"] and candidate["expiry_time"] is not None \
                and candidate["expiry_time"] <= now:
            if key in self._store:
                del self._store[key]
                return {"stored": False, "deleted": True, "cookie": None}
            return {"stored": False, "deleted": False, "cookie": None}

        # Fresh write or overwrite.  Overwriting an existing *unexpired*
        # cookie preserves its original creation_time and creation order.
        if existing is not None and not existing.is_expired(now):
            creation_time = existing.creation_time
            seq = existing.seq
        else:
            creation_time = now
            self._seq_counter += 1
            seq = self._seq_counter

        cookie = Cookie(
            name=candidate["name"],
            value=candidate["value"],
            domain=candidate["domain"],
            host_only=candidate["host_only"],
            path=candidate["path"],
            secure=candidate["secure"],
            http_only=candidate["http_only"],
            same_site=candidate["same_site"],
            persistent=candidate["persistent"],
            expiry_time=candidate["expiry_time"],
            creation_time=creation_time,
            seq=seq,
        )
        self._store[key] = cookie
        return {"stored": True, "deleted": False, "cookie": cookie.to_dict()}

    # -------------------------------------------------------------------- send
    def send(self, url, now, method="GET", site_context="same-site",
             top_level=True, api="http"):
        _validate_now(now)
        if not isinstance(method, str):
            raise CookieError("method must be a string")
        if site_context not in _VALID_SITE_CONTEXTS:
            raise CookieError(f"invalid site_context: {site_context!r}")
        if not isinstance(top_level, bool):
            raise CookieError("top_level must be a boolean")
        if api not in _VALID_API:
            raise CookieError(f"invalid api: {api!r}")

        scheme, req_host, req_path, _ = parse_request_url(url)
        method_upper = method.upper()

        matched = []
        for cookie in self._store.values():
            if cookie.is_expired(now):
                continue
            if not domain_matches(req_host, cookie.domain, cookie.host_only):
                continue
            if not path_matches(req_path, cookie.path):
                continue
            if cookie.secure and scheme != "https":
                continue
            # HttpOnly cookies are invisible to scripted access.
            if api == "script" and cookie.http_only:
                continue

            mode = cookie.same_site.lower() if isinstance(cookie.same_site, str) else "lax"
            if mode not in ("strict", "lax", "none"):
                mode = "lax"
            if site_context == "cross-site":
                if mode == "strict":
                    continue
                if mode == "lax":
                    if not (top_level and method_upper in ("GET", "HEAD")):
                        continue
                elif mode == "none" and scheme != "https":
                    # SameSite=None cookies require a secure transport.
                    continue
            matched.append(cookie)

        # RFC 6265bis sending order: longer path first, then oldest creation
        # time; the monotonic sequence breaks ties for equal timestamps.
        matched.sort(key=lambda c: (-len(c.path), c.creation_time, c.seq))

        header_parts = []
        cookies_out = []
        for cookie in matched:
            if cookie.name == "":
                # Nameless cookie serializes as the bare value (no '=').
                header_parts.append(cookie.value)
            else:
                header_parts.append(f"{cookie.name}={cookie.value}")
            cookies_out.append({
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
            })

        return {"header": "; ".join(header_parts), "cookies": cookies_out}

    # --------------------------------------------------------------- snapshot
    def snapshot(self, now):
        _validate_now(now)
        # Purge expired cookies, then report the remainder in the audit order
        # (domain, path, name).
        expired_keys = [key for key, cookie in self._store.items()
                        if cookie.is_expired(now)]
        for key in expired_keys:
            del self._store[key]

        items = sorted(self._store.values(),
                       key=lambda c: (c.domain, c.path, c.name))
        return {"count": len(items), "cookies": [c.to_dict() for c in items]}


def _validate_case_schema(case):
    """Validate the envelope of a JSON case; raise CookieError on misuse."""
    if not isinstance(case, dict):
        raise CookieError("case must be a JSON object")

    if "name" in case and case["name"] is not None and not isinstance(case["name"], str):
        raise CookieError("case 'name' must be a string")

    suffixes = case.get("public_suffixes", [])
    if not isinstance(suffixes, list) or any(not isinstance(item, str) for item in suffixes):
        raise CookieError("'public_suffixes' must be a list of strings")

    operations = case.get("operations", [])
    if not isinstance(operations, list):
        raise CookieError("'operations' must be a list")

    for index, op in enumerate(operations):
        if not isinstance(op, dict):
            raise CookieError(f"operation #{index} must be an object")
        kind = op.get("op")
        if kind not in ("receive", "send", "snapshot"):
            raise CookieError(f"operation #{index} has unsupported op: {kind!r}")

        # Every operation carries a non-negative integer now (bool rejected).
        now = op.get("now")
        if isinstance(now, bool) or not isinstance(now, int) or now < 0:
            raise CookieError(f"operation #{index} ({kind}) has invalid 'now': {now!r}")

        if kind in ("receive", "send"):
            url = op.get("url")
            if not isinstance(url, str) or not url:
                raise CookieError(f"operation #{index} ({kind}) has invalid 'url'")
            api = op.get("api", "http")
            if api not in _VALID_API:
                raise CookieError(f"operation #{index} ({kind}) has invalid 'api': {api!r}")

        if kind == "receive":
            if not isinstance(op.get("set_cookie"), str):
                raise CookieError(f"operation #{index} (receive) has invalid 'set_cookie'")

        if kind == "send":
            method = op.get("method", "GET")
            if not isinstance(method, str) or not method:
                raise CookieError(f"operation #{index} (send) has invalid 'method'")
            site_context = op.get("site_context", "same-site")
            if site_context not in _VALID_SITE_CONTEXTS:
                raise CookieError(
                    f"operation #{index} (send) has invalid 'site_context': {site_context!r}"
                )
            top_level = op.get("top_level", True)
            if not isinstance(top_level, bool):
                raise CookieError(f"operation #{index} (send) has invalid 'top_level'")


def evaluate_case(case, default_name="case"):
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"]:
        name = case["name"]
    else:
        name = default_name
    try:
        _validate_case_schema(case)
        jar = CookieJar(public_suffixes=case.get("public_suffixes", []))
        results = []
        for op in case["operations"]:
            kind = op["op"]
            if kind == "receive":
                out = jar.receive(
                    op["url"], op["set_cookie"], op["now"],
                    api=op.get("api", "http"),
                )
            elif kind == "send":
                out = jar.send(
                    op["url"], op["now"],
                    method=op.get("method", "GET"),
                    site_context=op.get("site_context", "same-site"),
                    top_level=op.get("top_level", True),
                    api=op.get("api", "http"),
                )
            else:  # snapshot
                out = jar.snapshot(op["now"])
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CookieError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
