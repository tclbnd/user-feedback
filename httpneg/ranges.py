"""Basic Range and If-Range prototype (incomplete RFC 9110 §13.1.5 & §14)."""
from email.utils import parsedate_to_datetime
from .negotiate import NegotiationError, _get_header, negotiate_representation


def parse_http_date(text):
    try:
        return int(parsedate_to_datetime(text).timestamp())
    except Exception:
        return None


def parse_etag(text):
    if not isinstance(text, str):
        return None
    s = text.strip()
    if s.startswith("W/"):
        return True, s[2:].strip('"')
    return (False, s[1:-1]) if len(s) >= 2 and s[0] == '"' and s[-1] == '"' else None


def evaluate_if_range(if_range, etag, last_modified):
    if if_range is None:
        return True
    s = if_range.strip()
    return (etag is not None and s == etag.strip()) or (last_modified is not None and s == last_modified.strip())


def parse_range_header(header, total_length, max_ranges=16):
    if not header or not header.startswith("bytes="):
        return {"status": 200, "multipart": False, "content_range": None, "ranges": []}
    ranges = []
    for spec in (p.strip() for p in header[6:].split(",") if p.strip()):
        if "-" not in spec:
            continue
        a, b = spec.split("-", 1)
        if not a:
            continue
        s, e = int(a), min(int(b) if b else total_length - 1, total_length - 1)
        ranges.append({"start": s, "end": e, "length": e - s + 1, "content_range": f"bytes {s}-{e}/{total_length}"})
    if not ranges:
        return {"status": 200, "multipart": False, "content_range": None, "ranges": []}
    return {"status": 206, "multipart": len(ranges) > 1, "content_range": ranges[0]["content_range"] if len(ranges) == 1 else None, "ranges": ranges}


def evaluate_range(headers, resource, max_ranges=16):
    if not isinstance(headers, dict) or not isinstance(resource, dict):
        raise NegotiationError("headers and resource must be objects")
    rng_h, ir_h = _get_header(headers, "Range"), _get_header(headers, "If-Range")
    if not rng_h:
        return {"status": 200, "if_range_matched": None, "multipart": False, "content_range": None, "ranges": []}
    ir_ok = evaluate_if_range(ir_h, resource.get("etag"), resource.get("last_modified")) if ir_h is not None else None
    if ir_ok is False:
        return {"status": 200, "if_range_matched": False, "multipart": False, "content_range": None, "ranges": []}
    res = parse_range_header(rng_h, resource["length"], max_ranges=max_ranges)
    return {"status": res["status"], "if_range_matched": ir_ok, "multipart": res["multipart"], "content_range": res["content_range"], "ranges": res["ranges"]}


def evaluate_request(request, resource):
    headers, variants = request.get("headers", {}), resource.get("variants")
    neg = negotiate_representation(headers, variants)
    if neg["status"] != 200:
        return {"status": 406, "selected": None, "content_type": None, "encoding": None, "language": None,
                "vary": neg["vary"], "etag": None, "if_range_matched": None, "multipart": False, "content_range": None, "ranges": []}
    chosen = next(v for v in variants if v["id"] == neg["selected"])
    rng = evaluate_range(headers, chosen, max_ranges=request.get("max_ranges", 16))
    return {"status": rng["status"], "selected": neg["selected"], "content_type": neg["content_type"], "encoding": neg["encoding"],
            "language": neg["language"], "vary": neg["vary"], "etag": chosen.get("etag"), "if_range_matched": rng["if_range_matched"],
            "multipart": rng["multipart"], "content_range": rng["content_range"], "ranges": rng["ranges"]}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise NegotiationError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "negotiate":
                out = negotiate_representation(op.get("headers"), op.get("variants"))
            elif k == "range":
                out = evaluate_range(op.get("headers"), op.get("resource"), max_ranges=op.get("max_ranges", 16))
            elif k == "dispatch":
                out = evaluate_request({"headers": op.get("headers"), "max_ranges": op.get("max_ranges", 16)}, {"variants": op.get("variants")})
            else:
                raise NegotiationError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except NegotiationError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
