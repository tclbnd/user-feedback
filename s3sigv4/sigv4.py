"""AWS Signature Version 4 canonicalization, signing and verification."""
import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

ALGORITHM = "AWS4-HMAC-SHA256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
UNSIGNED = "UNSIGNED-PAYLOAD"
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~")
DATE_RE = re.compile(r"\d{8}T\d{6}Z", re.ASCII)
MAX_SKEW = 900
MIN_EXPIRES = 1
MAX_EXPIRES = 604800
PRESIGN_KEYS = ("X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date", "X-Amz-Expires", "X-Amz-SignedHeaders", "X-Amz-Signature")
PRESIGN_KEY_SET = frozenset(PRESIGN_KEYS)
HEADER_WS_RE = re.compile(r"\s+")


class SigV4Error(ValueError):
    """Input document does not follow the case schema."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- helpers

def uri_encode(text):
    out = []
    for byte in text.encode("utf-8"):
        out.append(chr(byte) if byte in UNRESERVED else f"%{byte:02X}")
    return "".join(out)


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret, date, region, service):
    k = _hmac(("AWS4" + secret).encode("utf-8"), date)
    k = _hmac(k, region)
    k = _hmac(k, service)
    return _hmac(k, "aws4_request")


def parse_amz_date(text):
    if not isinstance(text, str) or not DATE_RE.fullmatch(text):
        raise Reject("BAD_DATE")
    try:
        return datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise Reject("BAD_DATE") from None


def _remove_dot_segments(path):
    out = []
    inp = path
    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = inp[2:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            inp = inp[3:]
            if out:
                out.pop()
        elif inp == "/..":
            inp = "/"
            if out:
                out.pop()
        elif inp in (".", ".."):
            inp = ""
        else:
            start = 1 if inp.startswith("/") else 0
            cut = inp.find("/", start)
            cut = len(inp) if cut < 0 else cut
            out.append(inp[:cut])
            inp = inp[cut:]
    return "".join(out) or "/"


def canonical_uri(path, service):
    # The contract hands us the raw, unencoded Unicode path, so apply the
    # RFC 3986 path normalization (remove dot segments, collapse repeated
    # slashes) before any percent encoding.
    path = _remove_dot_segments(re.sub(r"/{2,}", "/", path))
    segments = [uri_encode(seg) for seg in path.split("/")]
    if service != "s3":
        # SigV4's canonical URI rule: Amazon S3 encodes each path segment
        # once; every other AWS-style service percent-encodes the path
        # twice (the first pass turns e.g. a space into %20, the second pass
        # turns the '%' into %25, yielding %2520).
        segments = [uri_encode(seg) for seg in segments]
    return "/".join(segments) or "/"


def canonical_query(pairs, skip=()):
    items = sorted(((k, v) for k, v in pairs if k not in skip), key=lambda kv: kv[0])
    return "&".join(f"{uri_encode(k)}={uri_encode(v)}" if v else uri_encode(k) for k, v in items)


def normalize_header_value(value):
    """Normalize a header value for the canonical headers block.

    SigV4 requires trimming leading/trailing whitespace and collapsing runs
    of whitespace (spaces/tabs/folding) to a single space.
    """
    return HEADER_WS_RE.sub(" ", value).strip()


def header_map(headers):
    """Build the lower-cased canonical header map.

    Header names are case-insensitive. Repeated names (including names that
    only differ in case) are combined in request order into one comma
    separated value, as required for the canonical headers list.
    """
    merged = {}
    for name, value in headers:
        key = name.lower()
        normalized = normalize_header_value(value)
        if key in merged:
            merged[key] = f"{merged[key]},{normalized}"
        else:
            merged[key] = normalized
    return merged


def _payload_hash(req, presigned):
    # Query-string presigned S3 requests never bind the body: the canonical
    # payload hash is fixed to UNSIGNED-PAYLOAD.
    if presigned and req["service"] == "s3":
        return UNSIGNED
    headers = header_map(req["headers"])
    if "x-amz-content-sha256" in headers:
        # When the caller supplies x-amz-content-sha256 its value is the
        # payload hash used in the canonical request (a real digest or the
        # UNSIGNED-PAYLOAD streaming marker). The header is signed too.
        return headers["x-amz-content-sha256"]
    return sha256_hex(req["payload"].encode("utf-8"))


def build_canonical(req, signed, query_pairs, payload_hash, skip=()):
    hdrs = header_map(req["headers"])
    if "host" not in signed:
        raise Reject("HOST_NOT_SIGNED")
    missing = [h for h in signed if h not in hdrs]
    if missing:
        raise Reject("MISSING_HEADER")
    canon_headers = "".join(f"{h}:{hdrs[h]}\n" for h in signed)
    signed_str = ";".join(signed)
    text = "\n".join([
        req["method"], canonical_uri(req["path"], req["service"]), canonical_query(query_pairs, skip),
        canon_headers, signed_str, payload_hash,
    ])
    return text, signed_str


def _scope(date8, req):
    return f"{date8}/{req['region']}/{req['service']}/aws4_request"


def _string_to_sign(amz_date, scope, canonical):
    return "\n".join([ALGORITHM, amz_date, scope, sha256_hex(canonical.encode("utf-8"))])


def _signed_list(req):
    names = req.get("signed_headers")
    if names is None:
        names = header_map(req["headers"]).keys()
    return sorted({name.strip().lower() for name in names if name.strip()})


# ---------------------------------------------------------------- operations

def op_canonical(req):
    signed = _signed_list(req)
    ph = _payload_hash(req, False)
    text, signed_str = build_canonical(req, signed, req["query"], ph)
    return {"canonical_request": text, "signed_headers": signed_str, "payload_hash": ph}


def op_sign(req, cred):
    hdrs = header_map(req["headers"])
    if "x-amz-date" not in hdrs:
        raise Reject("MISSING_DATE")
    amz_date = hdrs["x-amz-date"]
    parse_amz_date(amz_date)
    signed = _signed_list(req)
    text, signed_str = build_canonical(req, signed, req["query"], _payload_hash(req, False))
    scope = _scope(amz_date[:8], req)
    sts = _string_to_sign(amz_date, scope, text)
    sig = hmac.new(signing_key(cred["secret_key"], amz_date[:8], req["region"], req["service"]), sts.encode("utf-8"), hashlib.sha256).hexdigest()
    auth = f"{ALGORITHM} Credential={cred['access_key']}/{scope}, SignedHeaders={signed_str}, Signature={sig}"
    return {"string_to_sign": sts, "signature": sig, "authorization": auth}


def op_presign(req, cred, amz_date, expires):
    parse_amz_date(amz_date)
    if isinstance(expires, bool) or not isinstance(expires, int) or not (MIN_EXPIRES <= expires <= MAX_EXPIRES):
        raise Reject("EXPIRES_OUT_OF_RANGE")
    signed = _signed_list(req)
    scope = _scope(amz_date[:8], req)
    pairs = [p for p in req["query"] if p[0] not in PRESIGN_KEYS] + [
        ("X-Amz-Algorithm", ALGORITHM), ("X-Amz-Credential", f"{cred['access_key']}/{scope}"),
        ("X-Amz-Date", amz_date), ("X-Amz-Expires", str(expires)), ("X-Amz-SignedHeaders", ";".join(signed)),
    ]
    text, _ = build_canonical(req, signed, pairs, _payload_hash(req, True))
    sts = _string_to_sign(amz_date, scope, text)
    sig = hmac.new(signing_key(cred["secret_key"], amz_date[:8], req["region"], req["service"]), sts.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"string_to_sign": sts, "signature": sig, "query": canonical_query(pairs) + "&X-Amz-Signature=" + sig}


AUTH_RE = re.compile(
    r"^AWS4-HMAC-SHA256\s+Credential=([^,\s]+)\s*,\s*"
    r"SignedHeaders=([^,\s]+)\s*,\s*Signature=([0-9a-f]{64})$"
)
EXPIRES_RE = re.compile(r"[0-9]+", re.ASCII)


def _parse_expires(raw):
    """Validate an X-Amz-Expires value: digits only within 1..604800."""
    if not isinstance(raw, str) or not EXPIRES_RE.fullmatch(raw):
        raise Reject("EXPIRES_OUT_OF_RANGE")
    value = int(raw)
    if not (MIN_EXPIRES <= value <= MAX_EXPIRES):
        raise Reject("EXPIRES_OUT_OF_RANGE")
    return value


def _check_scope(credential_text, cred, req, amz_date, malformed_code):
    """Validate the Credential scope. Raises the documented rejection codes."""
    parts = credential_text.split("/")
    if len(parts) != 5 or parts[4] != "aws4_request":
        raise Reject(malformed_code)
    if parts[0] != cred["access_key"]:
        raise Reject("UNKNOWN_ACCESS_KEY")
    expected_scope = _scope(amz_date[:8], req)
    if "/".join(parts[1:]) != expected_scope:
        raise Reject("SCOPE_MISMATCH")


def _parse_signed_headers(text, malformed_code):
    """Normalize a SignedHeaders list to the sorted, lower-cased unique names."""
    names = sorted({part.strip().lower() for part in text.split(";") if part.strip()})
    if not names:
        raise Reject(malformed_code)
    return names


def _check_credential(cred_text, cred, req, amz_date):
    """Legacy credential-scope check retained for compatibility.

    Returns the sentinel ``"MALFORMED"`` for a structurally bad scope and
    raises ``UNKNOWN_ACCESS_KEY`` / ``SCOPE_MISMATCH`` otherwise, matching
    the original helper contract.
    """
    parts = cred_text.split("/")
    if len(parts) != 5 or parts[4] != "aws4_request":
        return "MALFORMED"
    _check_scope(cred_text, cred, req, amz_date, "MALFORMED_AUTH")
    return None


def _verify_sig(req, cred, amz_date, signed, pairs, ph, given, skip=()):
    if "host" not in signed:
        raise Reject("HOST_NOT_SIGNED")
    text, _ = build_canonical(req, signed, pairs, ph, skip)
    sts = _string_to_sign(amz_date, _scope(amz_date[:8], req), text)
    want = hmac.new(signing_key(cred["secret_key"], amz_date[:8], req["region"], req["service"]), sts.encode("utf-8"), hashlib.sha256).hexdigest()
    if not isinstance(given, str) or not hmac.compare_digest(want, given):
        raise Reject("SIGNATURE_MISMATCH")


def op_verify(req, cred, now_text):
    now = parse_amz_date(now_text)
    hdrs = header_map(req["headers"])

    # Header-based Authorization signing takes precedence when present.
    if "authorization" in hdrs:
        m = AUTH_RE.match(hdrs["authorization"])
        if not m:
            raise Reject("MALFORMED_AUTH")
        if "x-amz-date" not in hdrs:
            raise Reject("MISSING_DATE")
        amz_date = hdrs["x-amz-date"]
        stamp = parse_amz_date(amz_date)
        _check_scope(m.group(1), cred, req, amz_date, "MALFORMED_AUTH")
        signed = _parse_signed_headers(m.group(2), "MALFORMED_AUTH")
        if abs((now - stamp).total_seconds()) > MAX_SKEW:
            raise Reject("REQUEST_TIME_SKEWED")
        _verify_sig(req, cred, amz_date, signed, req["query"],
                    _payload_hash(req, False), m.group(3))
        return {"mode": "header", "access_key": cred["access_key"]}

    # Query-string presigned URL authentication.
    if any(key == "X-Amz-Signature" for key, _ in req["query"]):
        preset = {}
        for key, value in req["query"]:
            if key in PRESIGN_KEY_SET:
                if key in preset:
                    # Duplicate X-Amz-* authentication parameters are ambiguous.
                    raise Reject("MALFORMED_QUERY")
                preset[key] = value
        if set(preset) != PRESIGN_KEY_SET or preset["X-Amz-Algorithm"] != ALGORITHM:
            raise Reject("MALFORMED_QUERY")
        amz_date = preset["X-Amz-Date"]
        stamp = parse_amz_date(amz_date)
        expires = _parse_expires(preset["X-Amz-Expires"])
        _check_scope(preset["X-Amz-Credential"], cred, req, amz_date, "MALFORMED_QUERY")
        # Expiry is inclusive of the boundary: only a `now` strictly later
        # than X-Amz-Date + X-Amz-Expires is expired.
        if now > stamp + timedelta(seconds=expires):
            raise Reject("EXPIRED")
        signed = _parse_signed_headers(preset["X-Amz-SignedHeaders"], "MALFORMED_QUERY")
        _verify_sig(req, cred, amz_date, signed, req["query"],
                    _payload_hash(req, True), preset["X-Amz-Signature"],
                    skip=("X-Amz-Signature",))
        return {"mode": "query", "access_key": cred["access_key"]}

    raise Reject("MISSING_AUTH")


# ---------------------------------------------------------------- schema

def _str(value, what, allow_empty=False):
    if not isinstance(value, str) or (not value and not allow_empty):
        raise SigV4Error(f"{what} must be a {'string' if allow_empty else 'non-empty string'}")
    return value


def _pairs(value, what):
    if not isinstance(value, list) or not all(
            isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in value):
        raise SigV4Error(f"{what} must be a list of [string, string] pairs")
    return [tuple(p) for p in value]


def normalize_request(raw):
    if not isinstance(raw, dict):
        raise SigV4Error("request must be an object")
    path = _str(raw.get("path"), "request.path")
    if not path.startswith("/"):
        raise SigV4Error("request.path must start with /")
    payload = raw.get("payload", "")
    if payload is None:
        payload = ""
    req = {
        "method": _str(raw.get("method"), "request.method"),
        "path": path,
        "service": _str(raw.get("service"), "request.service"),
        "region": _str(raw.get("region"), "request.region"),
        "query": _pairs(raw.get("query", []), "request.query"),
        "headers": _pairs(raw.get("headers", []), "request.headers"),
        "payload": _str(payload, "request.payload", allow_empty=True),
    }
    if "signed_headers" in raw:
        sh = raw["signed_headers"]
        if not isinstance(sh, list) or not sh or not all(isinstance(x, str) and x for x in sh):
            raise SigV4Error("request.signed_headers must be a non-empty list of strings")
        req["signed_headers"] = sh
    return req


def _cred(raw):
    if not isinstance(raw, dict):
        raise SigV4Error("credentials must be an object")
    return {"access_key": _str(raw.get("access_key"), "access_key"), "secret_key": _str(raw.get("secret_key"), "secret_key")}


def run_operation(op):
    if not isinstance(op, dict) or op.get("op") not in ("canonical", "sign", "presign", "verify"):
        raise SigV4Error("unknown operation")
    kind = op["op"]
    req = normalize_request(op.get("request"))
    cred = _cred(op.get("credentials")) if kind != "canonical" else None
    if kind == "presign":
        amz_date = _str(op.get("amz_date"), "amz_date")
        expires = op.get("expires")
        if not isinstance(expires, int) or isinstance(expires, bool):
            raise SigV4Error("expires must be an integer")
    if kind == "verify":
        now = _str(op.get("now"), "now")
    try:
        if kind == "canonical":
            extra = op_canonical(req)
        elif kind == "sign":
            extra = op_sign(req, cred)
        elif kind == "presign":
            extra = op_presign(req, cred, amz_date, expires)
        else:
            extra = op_verify(req, cred, now)
    except Reject as exc:
        return {"op": kind, "ok": False, "error_code": exc.code}
    return {"op": kind, "ok": True, "error_code": None, **extra}


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise SigV4Error("case must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise SigV4Error("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise SigV4Error("operations must be a non-empty list")
    return {"name": name, "valid": True, "error": None, "results": [run_operation(o) for o in ops]}
