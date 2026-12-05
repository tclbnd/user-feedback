"""RFC 5849 OAuth 1.0a signature base string, signing and verification."""
import base64
import hashlib
import hmac
import re
from urllib.parse import quote, unquote, urlsplit

FORM = "application/x-www-form-urlencoded"
DEFAULT_PORTS = {"http": 80, "https": 443}
METHODS = ("HMAC-SHA1", "PLAINTEXT")
WINDOW = 300
HEADER_PARAM = re.compile(r'^([A-Za-z0-9_.~%-]+)="([^"]*)"$')
DIGITS = re.compile(r"^[0-9]+$")


class OAuthError(Exception):
    """Schema level problem with an input file."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def percent_encode(text):
    return quote(text.encode("utf-8"), safe="")


def _form_pairs(text):
    pairs = []
    for piece in text.split("&"):
        if not piece:
            continue
        name, _, value = piece.partition("=")
        pairs.append((unquote(name), unquote(value)))
    return pairs


def _header_pairs(headers):
    for name, value in headers:
        if name.lower() != "authorization":
            continue
        scheme, _, rest = value.strip().partition(" ")
        if scheme.lower() != "oauth":
            continue
        pairs = []
        for piece in rest.split(","):
            piece = piece.strip()
            if not piece:
                continue
            m = HEADER_PARAM.match(piece)
            if not m:
                raise Reject("MALFORMED_HEADER")
            key = unquote(m.group(1))
            # RFC 5849 §3.5.1: the Authorization-header "realm" parameter
            # is a protection-realm hint and is never part of the signature
            # base string.  A "realm" carried in the query or body is an
            # ordinary request parameter and must be signed.
            if key == "realm":
                continue
            pairs.append((key, unquote(m.group(2))))
        return pairs
    return []


def collect(req):
    header = _header_pairs(req["headers"])
    query = _form_pairs(urlsplit(req["url"]).query)
    body = []
    ctype = (req.get("content_type") or "").split(";")[0].strip().lower()
    if ctype == FORM:
        body = _form_pairs(req.get("body") or "")
    return header + query + body


def base_uri(url):
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    default_port = DEFAULT_PORTS.get(scheme)
    # RFC 5849 §3.4.1.2: strip the port when it is the default for the
    # scheme (80 for http, 443 for https); keep every explicit non-default
    # port.
    netloc = host if port is None or port == default_port else f"{host}:{port}"
    return f"{scheme}://{netloc}{parts.path or '/'}"


def normalize(params):
    # RFC 5849 §3.4.1.3: encode first, then sort the encoded name/value
    # pairs by byte value (Python strings are ASCII here, so code-point
    # order equals byte order).  Sorting decoded tuples mis-orders pairs
    # such as "c@" (encoded c%40) against "c2".
    pairs = [(percent_encode(k), percent_encode(v)) for k, v in params if k != "oauth_signature"]
    pairs.sort()
    return "&".join(f"{k}={v}" for k, v in pairs)


def base_string(req):
    params = collect(req)
    norm = normalize(params)
    uri = base_uri(req["url"])
    text = "&".join([req["method"].upper(), percent_encode(uri), percent_encode(norm)])
    return text, norm, uri, params


def signing_key(consumer_secret, token_secret):
    # RFC 5849 §3.4.2: key = encode(consumer_secret) + "&" +
    # encode(token_secret); with no token the token secret is the empty
    # string, so the trailing ampersand is still present.
    return percent_encode(consumer_secret) + "&" + percent_encode(token_secret or "")


def signature(method, text, consumer_secret, token_secret):
    key = signing_key(consumer_secret, token_secret)
    if method == "PLAINTEXT":
        return key
    digest = hmac.new(key.encode("utf-8"), text.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _protocol(params):
    proto = {}
    for name, value in params:
        if name.startswith("oauth_"):
            if name in proto:
                raise Reject("DUPLICATE_PARAM")
            proto[name] = value
    return proto


def sign(req, consumer_secret, token_secret):
    text, _norm, _uri, params = base_string(req)
    proto = _protocol(params)
    method = proto.get("oauth_signature_method")
    if method is None:
        raise Reject("MISSING_PARAM")
    if method not in METHODS:
        raise Reject("UNSUPPORTED_METHOD")
    return {"base_string": text, "signature": signature(method, text, consumer_secret, token_secret)}


def verify(req, creds, now, seen):
    text, _norm, _uri, params = base_string(req)
    proto = _protocol(params)
    if any(k not in proto for k in ("oauth_consumer_key", "oauth_signature_method", "oauth_signature")):
        raise Reject("MISSING_PARAM")
    if proto.get("oauth_version", "1.0") != "1.0":
        raise Reject("BAD_VERSION")
    method = proto["oauth_signature_method"]
    if method not in METHODS:
        raise Reject("UNSUPPORTED_METHOD")
    if method != "PLAINTEXT" and ("oauth_timestamp" not in proto or "oauth_nonce" not in proto):
        raise Reject("MISSING_PARAM")
    if proto["oauth_consumer_key"] != creds["consumer_key"]:
        raise Reject("UNKNOWN_CONSUMER")
    token = proto.get("oauth_token")
    if (token or None) != (creds.get("token") or None):
        raise Reject("UNKNOWN_TOKEN")
    stamp = proto.get("oauth_timestamp")
    if stamp is not None:
        if not DIGITS.match(stamp):
            raise Reject("BAD_TIMESTAMP")
        if abs(now - int(stamp)) > WINDOW:
            raise Reject("TIMESTAMP_EXPIRED")
    expected = signature(method, text, creds["consumer_secret"], creds.get("token_secret"))
    if not hmac.compare_digest(expected.encode("utf-8"), proto["oauth_signature"].encode("utf-8")):
        raise Reject("SIGNATURE_MISMATCH")
    # The replay record is only consulted/updated after every other check
    # (including the signature) has passed, so a failed attempt can never
    # burn a nonce for the genuine retry that follows.
    nonce = proto.get("oauth_nonce")
    if nonce is not None:
        key = (proto["oauth_consumer_key"], token or "", stamp or "", nonce)
        if key in seen:
            raise Reject("NONCE_REUSED")
        seen.add(key)
    return {"consumer_key": proto["oauth_consumer_key"], "token": token or None}


def _request(raw):
    if not isinstance(raw, dict):
        raise OAuthError("request must be an object")
    method, url = raw.get("method"), raw.get("url")
    if not isinstance(method, str) or not method or not isinstance(url, str):
        raise OAuthError("request needs method and url")
    parts = urlsplit(url)
    if parts.scheme.lower() not in DEFAULT_PORTS or not parts.hostname:
        raise OAuthError("url must be an absolute http or https URL")
    headers = raw.get("headers", [])
    if not isinstance(headers, list) or not all(isinstance(h, list) and len(h) == 2 and all(isinstance(x, str) for x in h) for h in headers):
        raise OAuthError("headers must be [[name, value], ...]")
    body = raw.get("body") or ""
    ctype = raw.get("content_type")
    if not isinstance(body, str) or not (ctype is None or isinstance(ctype, str)):
        raise OAuthError("body and content_type must be strings")
    return {"method": method, "url": url, "headers": headers, "body": body, "content_type": ctype}


def _secret(op, key):
    value = op.get(key)
    if value is not None and not isinstance(value, str):
        raise OAuthError(f"{key} must be a string or null")
    return value


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise OAuthError("top level must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise OAuthError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise OAuthError("operations must be a non-empty list")
    seen = set()
    results = []
    for op in ops:
        if not isinstance(op, dict):
            raise OAuthError("operation must be an object")
        kind = op.get("op")
        req = _request(op.get("request"))
        try:
            if kind == "base_string":
                text, norm, uri, _p = base_string(req)
                body = {"base_string": text, "normalized_params": norm, "base_uri": uri}
            elif kind == "sign":
                if not isinstance(_secret(op, "consumer_secret"), str):
                    raise OAuthError("consumer_secret is required")
                body = sign(req, op["consumer_secret"], _secret(op, "token_secret"))
            elif kind == "verify":
                creds = op.get("credentials")
                now = op.get("now")
                if not isinstance(creds, dict) or not isinstance(creds.get("consumer_key"), str) or not isinstance(creds.get("consumer_secret"), str):
                    raise OAuthError("credentials need consumer_key and consumer_secret")
                if not isinstance(now, int) or isinstance(now, bool):
                    raise OAuthError("now must be an integer")
                body = verify(req, creds, now, seen)
            else:
                raise OAuthError(f"unknown op: {kind!r}")
            results.append({"op": kind, "ok": True, "error_code": None, **body})
        except Reject as exc:
            results.append({"op": kind, "ok": False, "error_code": exc.code})
    return {"name": name, "valid": True, "error": None, "results": results}
