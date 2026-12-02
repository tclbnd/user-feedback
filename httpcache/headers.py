"""Basic prototype header helpers (incomplete RFC 9110/9111 support)."""
from datetime import datetime, timezone


class CacheError(ValueError):
    """Raised on cache evaluation errors."""


def parse_http_date(raw):
    if not isinstance(raw, str):
        raise CacheError("HTTP-date must be string")
    try:
        dt = datetime.strptime(raw.strip(), "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError as exc:
        raise CacheError(f"unsupported date: {raw!r}") from exc


def parse_cache_control(value):
    text = ",".join(value) if isinstance(value, list) else (value or "")
    out = {}
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if "=" in item:
            k, v = item.split("=", 1)
            k, v = k.strip(), v.strip()
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = v
        else:
            out[item] = True
    return {k: out[k] for k in sorted(out)}


def parse_etag(raw):
    s = str(raw).strip()
    if s.startswith("W/") or s.startswith("w/"):
        return (True, s[2:].strip('"'))
    return (False, s.strip('"'))


def compare_etag(etag_a, etag_b, strong=True):
    a = parse_etag(etag_a) if isinstance(etag_a, str) else etag_a
    b = parse_etag(etag_b) if isinstance(etag_b, str) else etag_b
    return a[1] == b[1]


def match_vary(stored_request_headers, request_headers, response_headers):
    stored_h = stored_request_headers or {}
    req_h = request_headers or {}
    resp_h = response_headers or {}
    vary_raw = resp_h.get("Vary") or resp_h.get("vary") or ""
    if isinstance(vary_raw, list):
        vary_raw = ",".join(vary_raw)
    fields = sorted({p.strip().lower() for p in vary_raw.split(",") if p.strip()})
    mismatched = []
    for f in fields:
        sv = None
        for k, v in stored_h.items():
            if k == f or k.lower() == f:
                sv = v
                break
        rv = None
        for k, v in req_h.items():
            if k == f or k.lower() == f:
                rv = v
                break
        if sv != rv:
            mismatched.append(f)
    return {"vary_fields": fields, "vary_match": not mismatched, "vary_mismatched_fields": mismatched}
