"""Basic HTTP/1.1 request parser prototype (minimal Content-Length support only)."""
import base64


class HTTPGuardError(ValueError):
    """Raised on rejected HTTP/1.1 requests with an HTTP status code."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def parse_http1_request(raw_bytes, max_body_bytes=65536):
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    sep = raw_bytes.find(b"\r\n\r\n")
    sep_len = 4
    if sep == -1:
        sep = raw_bytes.find(b"\n\n")
        sep_len = 2
    if sep == -1:
        return {"ok": False, "status": 400, "error": "incomplete request headers"}
    head_text = raw_bytes[:sep].decode("latin-1")
    lines = head_text.splitlines()
    if not lines:
        return {"ok": False, "status": 400, "error": "empty request"}
    req_parts = lines[0].split()
    if len(req_parts) != 3:
        return {"ok": False, "status": 400, "error": "invalid request line"}
    method, target, version = req_parts
    headers = {}
    for line in lines[1:]:
        if ":" not in line:
            return {"ok": False, "status": 400, "error": "malformed header"}
        k, v = line.split(":", 1)
        headers.setdefault(k.strip().lower(), []).append(v.strip())
    host = headers.get("host", [""])[0]
    body_start = sep + sep_len
    body = b""
    framing = "none"
    content_length = None
    if "content-length" in headers:
        framing = "content_length"
        content_length = int(headers["content-length"][0])
        body = raw_bytes[body_start:body_start + content_length]
        consumed = body_start + len(body)
    else:
        consumed = body_start
    try:
        body_text = body.decode("utf-8")
    except UnicodeDecodeError:
        body_text = None
    return {
        "ok": True,
        "status": 200,
        "method": method,
        "target": target,
        "version": version,
        "host": host,
        "framing": framing,
        "transfer_encodings": [],
        "content_length": content_length,
        "headers": headers,
        "trailers": {},
        "merged_headers": {k: list(v) for k, v in headers.items()},
        "body_b64": base64.b64encode(body).decode("ascii"),
        "body_text": body_text,
        "body_length": len(body),
        "chunks": [],
        "consumed_bytes": consumed,
        "trailing_bytes": len(raw_bytes) - consumed,
        "error": None,
    }


def parse_http1_pipeline(raw_bytes, max_body_bytes=65536):
    res = parse_http1_request(raw_bytes, max_body_bytes=max_body_bytes)
    return {"ok": res["ok"], "requests": [res]}
