"""RFC 7616 HTTP Digest access authentication state engine."""
import hashlib
import hmac
import re

from .header import (
    DigestError,
    decode_ext_value,
    format_authentication_info,
    format_www_authenticate,
    normalize_uri,
    parse_auth_header,
    uri_in_domain,
    uris_equivalent,
)

_ALGORITHMS = {
    "md5": ("MD5", hashlib.md5, 32),
    "md5-sess": ("MD5-sess", hashlib.md5, 32),
    "sha-256": ("SHA-256", hashlib.sha256, 64),
    "sha-256-sess": ("SHA-256-sess", hashlib.sha256, 64),
}
_VALID_QOP = ("auth", "auth-int")
_NC_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_METHOD_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_UNSET = object()


def _canon_algorithm(value):
    if not isinstance(value, str):
        raise DigestError("algorithm must be a string")
    key = value.lower()
    if key not in _ALGORITHMS:
        raise DigestError(f"unsupported algorithm: {value!r}")
    return _ALGORITHMS[key][0]


def _hash_func(canonical):
    return _ALGORITHMS[canonical.lower()][1]


def _hex_len(canonical):
    return _ALGORITHMS[canonical.lower()][2]


def compute_ha1(username, realm, password, algorithm="MD5", nonce=None, cnonce=None):
    """H(A1) for the given algorithm, including the -sess derivation."""
    canonical = _canon_algorithm(algorithm)
    h = _hash_func(canonical)

    def hd(data):
        return h(data.encode("utf-8")).hexdigest()

    base = hd(f"{username}:{realm}:{password}")
    if canonical.lower().endswith("-sess"):
        if not cnonce:
            raise DigestError("cnonce is required for -sess algorithms")
        if not nonce:
            raise DigestError("nonce is required for -sess algorithms")
        return hd(f"{base}:{nonce}:{cnonce}")
    return base


def compute_digest(ha1, nonce, method, uri, qop=None, nc=None, cnonce=None,
                   body="", algorithm="MD5", is_response=False):
    """Compute the request response (or mutual rspauth) hex digest."""
    canonical = _canon_algorithm(algorithm)
    h = _hash_func(canonical)

    def hd(data):
        return h(data.encode("utf-8")).hexdigest()

    if qop == "auth-int":
        if is_response:
            a2 = f":{uri}:{hd(body or '')}"
        else:
            a2 = f"{method}:{uri}:{hd(body or '')}"
    elif is_response:
        a2 = f":{uri}"
    else:
        a2 = f"{method}:{uri}"
    ha2 = hd(a2)
    if qop:
        return hd(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return hd(f"{ha1}:{nonce}:{ha2}")


def _validate_qop_list(values):
    if not isinstance(values, list):
        raise DigestError("qop must be a list")
    out = []
    for item in values:
        if not isinstance(item, str) or item.lower() not in _VALID_QOP:
            raise DigestError(f"invalid qop value: {item!r}")
        low = item.lower()
        if low not in out:
            out.append(low)
    return out


def _validate_domain(values):
    if not isinstance(values, list) or not values:
        raise DigestError("domain must be a non-empty list")
    out = []
    for item in values:
        if not isinstance(item, str) or not item:
            raise DigestError("domain entries must be non-empty strings")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in item):
            raise DigestError("domain entry contains whitespace or control chars")
        if "#" in item or "?" in item:
            raise DigestError("domain entries must not contain query or fragment")
        normalize_uri(item)
        out.append(item)
    return out


def _validate_text(value, label):
    if not isinstance(value, str) or not value:
        raise DigestError(f"{label} must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise DigestError(f"{label} contains control characters")
    return value


def _validate_now(now):
    if not isinstance(now, int) or isinstance(now, bool) or now < 0:
        raise DigestError("now must be a non-negative int")
    return now


class DigestAuthServer:
    """Stateful RFC 7616 digest authentication server."""

    def __init__(self, realm, users, algorithm="SHA-256", qop=("auth",), domain=("/",),
                 opaque=None, nonce_ttl=300, userhash=False, charset_utf8=False):
        _validate_text(realm, "realm")
        if not isinstance(users, dict) or not users:
            raise DigestError("users must be a non-empty dict")
        for uname, pw in users.items():
            _validate_text(uname, "username")
            if not isinstance(pw, str) or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in pw):
                raise DigestError("password must be a string without control chars")
        if not isinstance(nonce_ttl, int) or isinstance(nonce_ttl, bool) or nonce_ttl <= 0:
            raise DigestError("nonce_ttl must be a positive int")
        if opaque is not None:
            _validate_text(opaque, "opaque")

        self.realm = realm
        self.users = dict(users)
        self.algorithm = _canon_algorithm(algorithm)
        self.qop = _validate_qop_list(list(qop))
        self.domain = _validate_domain(list(domain))
        self.opaque = opaque
        self.nonce_ttl = nonce_ttl
        self.userhash = bool(userhash)
        self.charset_utf8 = bool(charset_utf8)
        self._nonces = {}
        self._seq = 0

    def _next_nonce(self):
        self._seq += 1
        return f"n-{self._seq:04d}"

    def _register_nonce(self, nonce, now, algorithm, qop, domain, opaque, ttl,
                        userhash=None, charset_utf8=None):
        if nonce in self._nonces:
            raise DigestError(f"duplicate nonce: {nonce}")
        ttl_value = self.nonce_ttl if ttl is None else ttl
        if not isinstance(ttl_value, int) or isinstance(ttl_value, bool) or ttl_value <= 0:
            raise DigestError("ttl must be a positive int")
        record = {
            "nonce": nonce,
            "algorithm": _canon_algorithm(algorithm),
            "qop": _validate_qop_list(list(qop)),
            "domain": _validate_domain(list(domain)),
            "opaque": opaque,
            "userhash": self.userhash if userhash is None else bool(userhash),
            "charset_utf8": self.charset_utf8 if charset_utf8 is None else bool(charset_utf8),
            "issued_at": now,
            "expires_at": now + ttl_value,
            "last_nc": 0,
        }
        self._nonces[nonce] = record
        return record

    def challenge(self, now, nonce=None, algorithm=None, qop=None, domain=None,
                  opaque=_UNSET, ttl=None, userhash=None, charset_utf8=None):
        now = _validate_now(now)
        n = nonce if nonce is not None else self._next_nonce()
        _validate_text(n, "nonce")
        alg = self.algorithm if algorithm is None else _canon_algorithm(algorithm)
        q = self.qop if qop is None else _validate_qop_list(list(qop))
        dom = self.domain if domain is None else _validate_domain(list(domain))
        opq = self.opaque if opaque is _UNSET else opaque
        if opq is not None:
            _validate_text(opq, "opaque")
        uh = self.userhash if userhash is None else bool(userhash)
        cs = self.charset_utf8 if charset_utf8 is None else bool(charset_utf8)
        rec = self._register_nonce(n, now, alg, q, dom, opq, ttl, uh, cs)
        hdr = format_www_authenticate(self.realm, n, domain=dom, opaque=opq, stale=None,
                                      algorithm=alg, qop=q, charset_utf8=cs, userhash=uh)
        return {
            "nonce": n,
            "expires_at": rec["expires_at"],
            "algorithm": alg,
            "qop": q,
            "www_authenticate": hdr,
        }

    def verify(self, now, method, request_uri, authorization=None, body="",
               response_body="", host=None, scheme="https", retry_nonce=None, nextnonce=None):
        now = _validate_now(now)
        if not isinstance(method, str) or not _METHOD_RE.fullmatch(method):
            raise DigestError("invalid HTTP method")
        normalize_uri(request_uri)
        for label, value in (("body", body), ("response_body", response_body)):
            if not isinstance(value, str):
                raise DigestError(f"{label} must be a string")
        if scheme not in ("http", "https"):
            raise DigestError("scheme must be http or https")
        if host is not None:
            if not isinstance(host, str) or not host or any(
                ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in host
            ):
                raise DigestError("invalid host")
        if nextnonce is not None:
            _validate_text(nextnonce, "nextnonce")

        def reject(reason, record=None):
            policy = record
            if policy is None:
                policy = {
                    "algorithm": self.algorithm,
                    "qop": self.qop,
                    "domain": self.domain,
                    "opaque": self.opaque,
                    "userhash": self.userhash,
                    "charset_utf8": self.charset_utf8,
                }
            rn = retry_nonce if retry_nonce is not None else self._next_nonce()
            self._register_nonce(
                rn, now, policy["algorithm"], policy["qop"], policy["domain"],
                policy["opaque"], None, policy["userhash"], policy["charset_utf8"],
            )
            hdr = format_www_authenticate(
                self.realm, rn, domain=policy["domain"], opaque=policy["opaque"], stale=False,
                algorithm=policy["algorithm"], qop=policy["qop"],
                charset_utf8=policy["charset_utf8"], userhash=policy["userhash"],
            )
            return {
                "status": 401,
                "authenticated": False,
                "user": None,
                "algorithm": policy["algorithm"],
                "qop": None,
                "nc": None,
                "stale": False,
                "reason": reason,
                "www_authenticate": hdr,
                "authentication_info": None,
            }

        if not authorization or not authorization.strip():
            return reject("missing_auth")
        try:
            params = parse_auth_header(authorization)
        except DigestError:
            return reject("malformed_header")

        nonce = params.get("nonce")
        if not nonce:
            return reject("missing_parameter")
        record = self._nonces.get(nonce)
        if record is None:
            return reject("unknown_nonce")
        expired = now >= record["expires_at"]
        alg = record["algorithm"]

        realm_value = params.get("realm")
        if not realm_value:
            return reject("missing_parameter", record)
        if not hmac.compare_digest(realm_value, self.realm):
            return reject("realm_mismatch", record)

        auth_uri = params.get("uri")
        response = params.get("response")
        if not auth_uri or not response:
            return reject("missing_parameter", record)

        if record["opaque"] is not None:
            opaque_value = params.get("opaque")
            if not opaque_value or not hmac.compare_digest(opaque_value, record["opaque"]):
                return reject("opaque_mismatch", record)

        header_alg = _canon_algorithm(params["algorithm"]) if "algorithm" in params else "MD5"
        if header_alg != alg:
            return reject("algorithm_mismatch", record)

        qop_value = params.get("qop")
        if qop_value is None:
            if record["qop"]:
                return reject("qop_required", record)
            qop_norm = None
        else:
            qop_norm = qop_value.lower()
            if qop_norm not in record["qop"]:
                return reject("invalid_qop", record)

        cnonce = params.get("cnonce")
        nc_token = params.get("nc")
        if qop_norm is not None:
            if not cnonce:
                return reject("missing_parameter", record)
            if not nc_token or not _NC_RE.fullmatch(nc_token):
                return reject("invalid_nc", record)
            nc_int = int(nc_token, 16)
            if nc_int < 1:
                return reject("invalid_nc", record)
            if nc_int <= record["last_nc"]:
                return reject("nonce_replay", record)
        else:
            nc_int = None
            if nc_token is not None and not _NC_RE.fullmatch(nc_token):
                return reject("invalid_nc", record)

        # -sess algorithms always require a cnonce, even in RFC 2069 mode.
        if alg.lower().endswith("-sess") and not cnonce:
            return reject("missing_parameter", record)

        try:
            if not uris_equivalent(auth_uri, request_uri, scheme=scheme, host=host):
                return reject("uri_mismatch", record)
            if not uri_in_domain(request_uri, record["domain"], scheme=scheme, host=host):
                return reject("domain_mismatch", record)
        except DigestError:
            return reject("uri_mismatch", record)

        userhash_value = params.get("userhash", "false").lower()
        if userhash_value not in ("true", "false"):
            return reject("invalid_userhash", record)
        wants_userhash = userhash_value == "true"
        has_username = "username" in params and params["username"] != ""
        has_ext = "username*" in params
        if has_username and has_ext:
            return reject("conflicting_username", record)
        if wants_userhash and has_ext:
            return reject("userhash_with_ext_username", record)
        if not has_username and not has_ext:
            return reject("missing_parameter", record)

        if has_ext:
            try:
                real_user = decode_ext_value(params["username*"])
            except DigestError:
                return reject("invalid_username_ext", record)
            if not real_user:
                return reject("missing_parameter", record)
            if real_user not in self.users:
                return reject("bad_credentials", record)
        elif wants_userhash:
            matched = None
            for candidate in self.users:
                expected = _hash_func(alg)(
                    f"{candidate}:{self.realm}".encode("utf-8")
                ).hexdigest()
                if hmac.compare_digest(params["username"].lower(), expected):
                    matched = candidate
                    break
            if matched is None:
                return reject("invalid_userhash", record)
            real_user = matched
        else:
            real_user = params["username"]
            if real_user not in self.users:
                return reject("bad_credentials", record)

        ha1 = compute_ha1(real_user, self.realm, self.users[real_user],
                          algorithm=alg, nonce=nonce, cnonce=cnonce)
        expected = compute_digest(ha1, nonce, method, auth_uri, qop=qop_norm, nc=nc_token,
                                  cnonce=cnonce, body=body, algorithm=alg)
        if len(response) != _hex_len(alg) or not hmac.compare_digest(response.lower(), expected):
            return reject("bad_credentials", record)

        if expired:
            rn = retry_nonce if retry_nonce is not None else self._next_nonce()
            self._register_nonce(
                rn, now, alg, record["qop"], record["domain"], record["opaque"],
                None, record["userhash"], record["charset_utf8"],
            )
            hdr = format_www_authenticate(
                self.realm, rn, domain=record["domain"], opaque=record["opaque"], stale=True,
                algorithm=alg, qop=record["qop"],
                charset_utf8=record["charset_utf8"], userhash=record["userhash"],
            )
            return {
                "status": 401,
                "authenticated": False,
                "user": None,
                "algorithm": alg,
                "qop": None,
                "nc": None,
                "stale": True,
                "reason": "nonce_expired",
                "www_authenticate": hdr,
                "authentication_info": None,
            }

        if qop_norm is not None:
            record["last_nc"] = nc_int
        if nextnonce is not None:
            self._register_nonce(
                nextnonce, now, alg, record["qop"], record["domain"], record["opaque"],
                None, record["userhash"], record["charset_utf8"],
            )

        rspauth = compute_digest(ha1, nonce, method, auth_uri, qop=qop_norm, nc=nc_token,
                                 cnonce=cnonce, body=response_body, algorithm=alg,
                                 is_response=True)
        auth_info = format_authentication_info(
            rspauth, qop=qop_norm, cnonce=cnonce, nc=nc_token, nextnonce=nextnonce,
        )
        return {
            "status": 200,
            "authenticated": True,
            "user": real_user,
            "algorithm": alg,
            "qop": qop_norm,
            "nc": nc_int,
            "stale": False,
            "reason": "ok",
            "www_authenticate": None,
            "authentication_info": auth_info,
        }

    def snapshot(self, now):
        now = _validate_now(now)
        items = sorted(self._nonces.values(), key=lambda r: r["nonce"])
        return {
            "count": len(items),
            "nonces": [
                {
                    "nonce": r["nonce"],
                    "algorithm": r["algorithm"],
                    "qop": r["qop"],
                    "last_nc": r["last_nc"],
                    "issued_at": r["issued_at"],
                    "expires_at": r["expires_at"],
                    "expired": now >= r["expires_at"],
                }
                for r in items
            ],
        }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("server"), dict):
            raise DigestError("case must be an object with server")
        s = case["server"]
        srv = DigestAuthServer(
            s.get("realm"),
            s.get("users"),
            algorithm=s.get("algorithm", "SHA-256"),
            qop=s.get("qop", ["auth"]),
            domain=s.get("domain", ["/"]),
            opaque=s.get("opaque"),
            nonce_ttl=s.get("nonce_ttl", 300),
            userhash=s.get("userhash", False),
            charset_utf8=s.get("charset_utf8", False),
        )
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise DigestError("operations must be a list")
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise DigestError("operation must be an object")
            kind = op.get("op")
            if kind == "challenge":
                out = srv.challenge(
                    op.get("now"), op.get("nonce"), op.get("algorithm"), op.get("qop"),
                    op.get("domain"), op.get("opaque"), op.get("ttl"),
                    op.get("userhash"), op.get("charset_utf8"),
                )
            elif kind == "verify":
                out = srv.verify(
                    op.get("now"), op.get("method"), op.get("request_uri"),
                    op.get("authorization"), op.get("body", ""), op.get("response_body", ""),
                    op.get("host"), op.get("scheme", "https"),
                    op.get("retry_nonce"), op.get("nextnonce"),
                )
            elif kind == "snapshot":
                out = srv.snapshot(op.get("now"))
            else:
                raise DigestError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except DigestError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
