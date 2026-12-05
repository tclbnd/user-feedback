"""AWS Signature Version 4 canonicalization, signing and verification."""
import hashlib
import hmac
import re
from datetime import datetime, timezone

ALGORITHM = "AWS4-HMAC-SHA256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
UNSIGNED = "UNSIGNED-PAYLOAD"
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~")
DATE_RE = re.compile(r"\d{8}T\d{6}Z", re.ASCII)
MAX_SKEW = 900
PRESIGN_KEYS = ("X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date", "X-Amz-Expires", "X-Amz-SignedHeaders", "X-Amz-Signature")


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
    path = _remove_dot_segments(re.sub(r"/{2,}", "/", path))
    return "/".join(uri_encode(seg) for seg in path.split("/")) or "/"


def canonical_query(pairs, skip=()):
    items = sorted(((k, v) for k, v in pairs if k not in skip), key=lambda kv: kv[0])
    return "&".join(f"{uri_encode(k)}={uri_encode(v)}" if v else uri_encode(k) for k, v in items)


def header_map(headers):
    merged = {}
    for name, value in headers:
        merged[name.lower()] = value.strip()
    return merged


def _payload_hash(req, presigned):
    if presigned:
        return UNSIGNED if req["service"] == "s3" else sha256_hex(req["payload"].encode("utf-8"))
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
    return sorted({n.lower() for n in names})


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
    if expires < 1:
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


AUTH_RE = re.compile(r"AWS4-HMAC-SHA256 Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*Signature=([0-9a-f]{64})")


def _check_credential(cred_text, cred, req, amz_date):
    parts = cred_text.split("/")
    if len(parts) != 5 or parts[4] != "aws4_request":
        return "MALFORMED"
    if parts[0] != cred["access_key"]:
        raise Reject("UNKNOWN_ACCESS_KEY")
    if parts[1] != amz_date[:8] or parts[2] != req["region"] or parts[3] != req["service"]:
        raise Reject("SCOPE_MISMATCH")
    return None


def _verify_sig(req, cred, amz_date, signed, pairs, ph, given, skip=()):
    if "host" not in signed:
        raise Reject("HOST_NOT_SIGNED")
    text, _ = build_canonical(req, signed, pairs, ph, skip)
    sts = _string_to_sign(amz_date, _scope(amz_date[:8], req), text)
    want = hmac.new(signing_key(cred["secret_key"], amz_date[:8], req["region"], req["service"]), sts.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, given):
        raise Reject("SIGNATURE_MISMATCH")


def op_verify(req, cred, now_text):
    now = parse_amz_date(now_text)
    hdrs = header_map(req["headers"])
    query_keys = [k for k, _ in req["query"]]
    if "authorization" in hdrs:
        m = AUTH_RE.fullmatch(hdrs["authorization"])
        if not m:
            raise Reject("MALFORMED_AUTH")
        if "x-amz-date" not in hdrs:
            raise Reject("MISSING_DATE")
        amz_date = hdrs["x-amz-date"]
        stamp = parse_amz_date(amz_date)
        if _check_credential(m.group(1), cred, req, amz_date):
            raise Reject("MALFORMED_AUTH")
        signed = m.group(2).split(";")
        if abs((now - stamp).total_seconds()) > MAX_SKEW:
            raise Reject("REQUEST_TIME_SKEWED")
        _verify_sig(req, cred, amz_date, signed, req["query"], _payload_hash(req, False), m.group(3))
        return {"mode": "header", "access_key": cred["access_key"]}
    if "X-Amz-Signature" in query_keys:
        values = {}
        for k, v in req["query"]:
            if k in PRESIGN_KEYS:
                if k in values:
                    raise Reject("MALFORMED_QUERY")
                values[k] = v
        if set(values) != set(PRESIGN_KEYS) or values["X-Amz-Algorithm"] != ALGORITHM:
            raise Reject("MALFORMED_QUERY")
        amz_date = values["X-Amz-Date"]
        stamp = parse_amz_date(amz_date)
        raw = values["X-Amz-Expires"]
        if not re.fullmatch(r"[0-9]+", raw, re.ASCII) or int(raw) < 1:
            raise Reject("EXPIRES_OUT_OF_RANGE")
        if _check_credential(values["X-Amz-Credential"], cred, req, amz_date):
            raise Reject("MALFORMED_QUERY")
        if (now - stamp).total_seconds() >= int(raw):
            raise Reject("EXPIRED")
        signed = values["X-Amz-SignedHeaders"].split(";")
        _verify_sig(req, cred, amz_date, signed, req["query"], _payload_hash(req, True),
                    values["X-Amz-Signature"], skip=("X-Amz-Signature",))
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
