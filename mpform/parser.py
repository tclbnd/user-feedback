"""Basic multipart body splitter and case evaluator."""
import base64
import hashlib

from .headers import MultipartError, extract_boundary, parse_content_disposition, parse_part_headers


class SchemaError(ValueError):
    """Error raised for malformed case input."""


class MultipartStreamParser:
    def __init__(self, content_type, max_parts=64):
        self.boundary = extract_boundary(content_type)
        self.max_parts = max_parts
        self._buf = bytearray()

    def feed(self, chunk):
        if chunk:
            self._buf.extend(chunk)

    def finish(self):
        delim = b"--" + self.boundary.encode("ascii")
        chunks = bytes(self._buf).split(delim)
        out = []
        for item in chunks[1:]:
            if item.startswith(b"--"):
                break
            out.append(item.strip(b"\r\n"))
        return out


def _assemble(boundary, raw_parts):
    fields, parts = {}, []
    for raw in raw_parts:
        sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
        if sep not in raw:
            raise MultipartError("MALFORMED_HEADERS", "missing header separator")
        head_b, body_b = raw.split(sep, 1)
        hdrs = parse_part_headers(head_b)
        cd = parse_content_disposition(hdrs.get("content-disposition", [""])[0])
        ct_raw = hdrs.get("content-type", ["text/plain"])[0]
        media = ct_raw.split(";", 1)[0].strip().lower()
        is_file = cd["filename_source"] is not None
        digest = hashlib.sha256(body_b).hexdigest()
        if is_file:
            text_val, eff_cs = None, None
        else:
            text_val, eff_cs = body_b.decode("utf-8", errors="replace"), "utf-8"
            fields.setdefault(cd["name"], []).append(text_val)
        parts.append({
            "name": cd["name"], "filename": cd["filename"], "filename_source": cd["filename_source"],
            "content_type": media, "charset": eff_cs, "headers": hdrs, "is_file": is_file,
            "size": len(body_b), "text": text_val, "sha256": digest,
        })
    return {"boundary": boundary, "default_charset": "utf-8", "part_count": len(parts), "fields": fields, "parts": parts}


def parse_multipart(content_type, body, filename_policy="reject", max_parts=64):
    parser = MultipartStreamParser(content_type, max_parts=max_parts)
    parser.feed(body)
    return _assemble(parser.boundary, parser.finish())


def parse_multipart_chunks(content_type, chunks, filename_policy="reject", max_parts=64):
    return parse_multipart(content_type, b"".join(chunks), filename_policy=filename_policy, max_parts=max_parts)


def evaluate_operation(item):
    op = item.get("op")
    ct = item.get("content_type", "")
    try:
        if op == "parse":
            body = base64.b64decode(item["body_b64"]) if "body_b64" in item else item["body_text"].encode("utf-8")
            res = parse_multipart(ct, body)
        elif op == "parse_chunks":
            chunks = [base64.b64decode(c) for c in item["chunks_b64"]]
            res = parse_multipart_chunks(ct, chunks)
        else:
            raise SchemaError(f"unknown op: {op!r}")
        return {"op": op, "ok": True, "error_code": None, "error": None, **res}
    except MultipartError as exc:
        return {
            "op": op, "ok": False, "error_code": exc.code, "error": str(exc),
            "boundary": None, "default_charset": None, "part_count": 0, "fields": {}, "parts": [],
        }


def evaluate_case(case, default_name="case"):
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    try:
        ops = case["operations"]
        return {"name": name, "valid": True, "error": None, "results": [evaluate_operation(o) for o in ops]}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
