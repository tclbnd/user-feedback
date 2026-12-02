"""Basic MD5 HTTP Digest authentication engine (prototype)."""
import hashlib

from .header import DigestError, format_www_authenticate, parse_auth_header, uri_in_domain, uris_equivalent


def compute_ha1(username, realm, password, algorithm="MD5", nonce=None, cnonce=None):
    return hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()


def compute_digest(ha1, nonce, method, uri, qop=None, nc=None, cnonce=None,
                   body="", algorithm="MD5", is_response=False):
    ha2 = hashlib.md5(f"{method}:{uri}".encode("utf-8")).hexdigest()
    tail = f"{nonce}:{nc}:{cnonce}:{qop}:{ha2}" if qop else f"{nonce}:{ha2}"
    return hashlib.md5(f"{ha1}:{tail}".encode("utf-8")).hexdigest()


class DigestAuthServer:
    """Minimal MD5 auth-only prototype."""

    def __init__(self, realm, users, algorithm="SHA-256", qop=("auth",), domain=("/",),
                 opaque=None, nonce_ttl=300, userhash=False, charset_utf8=False):
        if not isinstance(realm, str) or not realm or not isinstance(users, dict):
            raise DigestError("invalid server configuration")
        self.realm, self.users = realm, dict(users)
        self.algorithm, self.qop, self.domain = algorithm, list(qop), list(domain)
        self.opaque, self.nonce_ttl = opaque, nonce_ttl
        self.userhash, self.charset_utf8 = bool(userhash), bool(charset_utf8)
        self._nonces, self._seq = {}, 0

    def _next_nonce(self):
        self._seq += 1
        return f"n-{self._seq:04d}"

    def challenge(self, now, nonce=None, algorithm=None, qop=None, domain=None,
                  opaque=None, ttl=None, userhash=None, charset_utf8=None):
        n = nonce if nonce is not None else self._next_nonce()
        alg = algorithm or self.algorithm
        q = list(self.qop if qop is None else qop)
        dom = list(self.domain if domain is None else domain)
        opq = self.opaque if opaque is None else opaque
        exp = now + (self.nonce_ttl if ttl is None else ttl)
        self._nonces[n] = {"nonce": n, "algorithm": alg, "qop": q, "domain": dom,
                           "opaque": opq, "issued_at": now, "expires_at": exp, "last_nc": 0}
        hdr = format_www_authenticate(self.realm, n, domain=dom, opaque=opq, algorithm=alg, qop=q)
        return {"nonce": n, "expires_at": exp, "algorithm": alg, "qop": q, "www_authenticate": hdr}

    def verify(self, now, method, request_uri, authorization=None, body="",
               response_body="", host=None, scheme="https", retry_nonce=None, nextnonce=None):
        def fail(reason, alg=self.algorithm):
            rn = retry_nonce if retry_nonce is not None else self._next_nonce()
            hdr = format_www_authenticate(self.realm, rn, domain=self.domain, opaque=self.opaque,
                                          stale=False, algorithm=alg, qop=self.qop)
            return {"status": 401, "authenticated": False, "user": None, "algorithm": alg, "qop": None,
                    "nc": None, "stale": False, "reason": reason, "www_authenticate": hdr, "authentication_info": None}

        if not authorization:
            return fail("missing_auth")
        try:
            p = parse_auth_header(authorization)
        except DigestError:
            return fail("malformed_header")
        rec = self._nonces.get(p.get("nonce"))
        if rec is None:
            return fail("unknown_nonce")
        if now >= rec["expires_at"]:
            return fail("nonce_expired", rec["algorithm"])
        user = p.get("username")
        if user not in self.users:
            return fail("bad_credentials", rec["algorithm"])
        if not uris_equivalent(p.get("uri", ""), request_uri, scheme=scheme, host=host):
            return fail("uri_mismatch", rec["algorithm"])
        if not uri_in_domain(request_uri, rec["domain"], scheme=scheme, host=host):
            return fail("domain_mismatch", rec["algorithm"])
        ha1 = compute_ha1(user, self.realm, self.users[user])
        qop, nc = p.get("qop"), p.get("nc")
        if p.get("response") != compute_digest(ha1, p["nonce"], method, p.get("uri", ""), qop=qop, nc=nc, cnonce=p.get("cnonce")):
            return fail("bad_credentials", rec["algorithm"])
        nc_int = int(nc, 16) if nc else None
        if nc_int is not None:
            rec["last_nc"] = nc_int
        return {"status": 200, "authenticated": True, "user": user, "algorithm": rec["algorithm"], "qop": qop,
                "nc": nc_int, "stale": False, "reason": "ok", "www_authenticate": None, "authentication_info": None}

    def snapshot(self, now):
        items = sorted(self._nonces.values(), key=lambda x: x["nonce"])
        return {"count": len(items), "nonces": [
            {"nonce": r["nonce"], "algorithm": r["algorithm"], "qop": r["qop"], "last_nc": r["last_nc"],
             "issued_at": r["issued_at"], "expires_at": r["expires_at"], "expired": now >= r["expires_at"]}
            for r in items
        ]}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("server"), dict):
            raise DigestError("case must be an object with server")
        s = case["server"]
        srv = DigestAuthServer(s.get("realm"), s.get("users"), s.get("algorithm", "SHA-256"),
                               s.get("qop", ["auth"]), s.get("domain", ["/"]), s.get("opaque"),
                               s.get("nonce_ttl", 300), s.get("userhash", False), s.get("charset_utf8", False))
        results = []
        for op in case.get("operations", []):
            kind = op.get("op")
            if kind == "challenge":
                out = srv.challenge(op.get("now"), op.get("nonce"), op.get("algorithm"), op.get("qop"),
                                    op.get("domain"), op.get("opaque"), op.get("ttl"),
                                    op.get("userhash"), op.get("charset_utf8"))
            elif kind == "verify":
                out = srv.verify(op.get("now"), op.get("method"), op.get("request_uri"),
                                 op.get("authorization"), op.get("body", ""), op.get("response_body", ""),
                                 op.get("host"), op.get("scheme", "https"), op.get("retry_nonce"), op.get("nextnonce"))
            elif kind == "snapshot":
                out = srv.snapshot(op.get("now"))
            else:
                raise DigestError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except DigestError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
