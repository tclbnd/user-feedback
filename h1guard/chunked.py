"""RFC 9112 section 7 chunked transfer decoder, trailer guard and case runner."""
import base64

from .parser import (
    HTTPGuardError,
    _FORBIDDEN_VALUE_BYTES,
    _TCHAR,
    _parse_field_line,
    _read_strict_line,
    parse_http1_pipeline,
    parse_http1_request,
)

# RFC 9112 section 7.1.2 / RFC 9110 section 6.5.1: framing and
# message-control fields are never allowed as trailer fields.
FORBIDDEN_TRAILERS = frozenset({
    "host",
    "content-length",
    "transfer-encoding",
    "authorization",
    "te",
    "trailer",
    "cache-control",
    "expect",
})


def decode_chunked_body(data, pos=0, max_body_bytes=65536):
    """Strictly decode a chunked body starting at ``pos``.

    Returns ``{"body", "chunks", "trailers", "consumed"}`` where each
    chunk entry is ``{"size", "ext", "data_b64"}``.  Raises
    :class:`HTTPGuardError` (400/413) on every framing violation.
    """
    body_parts = []
    chunks = []
    total = 0
    while True:
        line, pos = _read_strict_line(data, pos)
        size, ext = _parse_chunk_size_line(line)
        if size > max_body_bytes - total:
            raise HTTPGuardError(413, "chunked body exceeds max_body_bytes")
        if len(data) - pos < size + 2:
            raise HTTPGuardError(400, "truncated chunk: fewer data bytes than chunk-size")
        # Chunk data is opaque payload and may contain any bytes (including
        # bare CR/LF); consume exactly chunk-size bytes and require the two
        # immediately following bytes to be a strict CRLF terminator.  A
        # zero-size chunk has no data section and no extra terminator: its
        # header line CRLF was already consumed by _read_strict_line.
        chunk_data = data[pos:pos + size]
        if size:
            if data[pos + size:pos + size + 2] != b"\r\n":
                raise HTTPGuardError(400, "chunk data must be immediately followed by CRLF")
            pos += size + 2
        chunks.append({
            "size": size,
            "ext": ext,
            "data_b64": base64.b64encode(chunk_data).decode("ascii"),
        })
        body_parts.append(chunk_data)
        total += size
        if size == 0:
            trailers, pos = _parse_trailers(data, pos)
            return {
                "body": b"".join(body_parts),
                "chunks": chunks,
                "trailers": trailers,
                "consumed": pos,
            }


def _parse_chunk_size_line(line):
    """Parse ``chunk-size [BWS ; chunk-ext]`` and return (size, ext_text)."""
    if not line or line[0] in (0x20, 0x09):
        raise HTTPGuardError(400, "chunk-size must start with a hex digit, no leading whitespace")
    semi = line.find(b";")
    if semi == -1:
        size_b = line
        if size_b != size_b.strip(b" \t"):
            raise HTTPGuardError(400, "trailing whitespace on chunk-size line")
    else:
        size_b = line[:semi].strip(b" \t")
        _validate_chunk_ext(line[semi:])
    if not size_b or not all(ch in b"0123456789abcdefABCDEF" for ch in size_b):
        raise HTTPGuardError(400, "chunk-size must be strict hexadecimal with no sign or 0x prefix")
    return int(size_b, 16), line[semi:].decode("latin-1") if semi != -1 else ""


def _validate_chunk_ext(ext):
    """Validate (and ignore) the ``; name [= (token | quoted-string)]`` chain."""
    i = 0
    n = len(ext)
    while i < n:
        while i < n and ext[i] in (0x20, 0x09):  # BWS
            i += 1
        if i >= n:
            raise HTTPGuardError(400, "malformed chunk extension: dangling whitespace")
        if ext[i] != 0x3B:  # ';'
            raise HTTPGuardError(400, "malformed chunk extension: expected ';'")
        i += 1
        while i < n and ext[i] in (0x20, 0x09):  # BWS
            i += 1
        start = i
        while i < n and ext[i] in _TCHAR:
            i += 1
        if i == start:
            raise HTTPGuardError(400, "malformed chunk extension: expected ext-name token")
        while i < n and ext[i] in (0x20, 0x09):  # BWS
            i += 1
        if i < n and ext[i] == 0x3D:  # '='
            i += 1
            while i < n and ext[i] in (0x20, 0x09):  # BWS
                i += 1
            if i >= n:
                raise HTTPGuardError(400, "malformed chunk extension: missing ext-value")
            if ext[i] == 0x22:  # quoted-string
                i = _skip_quoted_string(ext, i)
            else:
                vstart = i
                while i < n and ext[i] in _TCHAR:
                    i += 1
                if i == vstart:
                    raise HTTPGuardError(400, "malformed chunk extension: invalid ext-value")
    return True


def _skip_quoted_string(ext, i):
    i += 1  # opening quote
    n = len(ext)
    while i < n:
        ch = ext[i]
        if ch == 0x22:  # closing quote
            return i + 1
        if ch == 0x5C:  # backslash: quoted-pair
            if i + 1 >= n:
                raise HTTPGuardError(400, "malformed chunk extension: dangling escape")
            i += 2
            continue
        if ch in _FORBIDDEN_VALUE_BYTES:
            raise HTTPGuardError(400, "malformed chunk extension: control character in quoted-string")
        i += 1
    raise HTTPGuardError(400, "malformed chunk extension: unterminated quoted-string")


def _parse_trailers(data, pos):
    """Parse trailer fields until the empty terminator line (RFC 9112 §7.1.2)."""
    trailers = {}
    while True:
        line, pos = _read_strict_line(data, pos)
        if not line:
            break
        name, value = _parse_field_line(line)
        if name in FORBIDDEN_TRAILERS:
            raise HTTPGuardError(400, f"forbidden trailer field: {name}")
        trailers.setdefault(name, []).append(value)
    return trailers, pos


def _extract_bytes(op_obj):
    if ("raw" in op_obj) == ("raw_b64" in op_obj):
        raise ValueError("provide exactly one of raw or raw_b64")
    if "raw" in op_obj:
        if not isinstance(op_obj["raw"], str):
            raise ValueError("raw must be a str")
        return op_obj["raw"].encode("utf-8")
    if not isinstance(op_obj["raw_b64"], str):
        raise ValueError("raw_b64 must be a str")
    try:
        return base64.b64decode(op_obj["raw_b64"], validate=True)
    except Exception as exc:
        raise ValueError(f"invalid raw_b64: {exc}")


def evaluate_case(case, default_name="case"):
    """Validate one fixture case object and execute its operations."""
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list) \
            or not case["operations"]:
        return {
            "name": case.get("name", default_name) if isinstance(case, dict) else default_name,
            "valid": False,
            "error": "invalid case: operations must be a non-empty list",
            "results": [],
        }
    name = case.get("name") or default_name
    if not isinstance(name, str):
        return {"name": default_name, "valid": False, "error": "invalid name", "results": []}
    results = []
    try:
        for op_obj in case["operations"]:
            if not isinstance(op_obj, dict) or not isinstance(op_obj.get("op"), str):
                raise ValueError("each operation must be an object with a string op")
            raw = _extract_bytes(op_obj)
            limit = op_obj.get("max_body_bytes", 65536)
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("max_body_bytes must be a non-negative non-bool int")
            op = op_obj["op"]
            if op == "inspect":
                res = parse_http1_request(raw, max_body_bytes=limit)
                results.append({"op": "inspect", **res})
            elif op == "pipeline":
                res = parse_http1_pipeline(raw, max_body_bytes=limit)
                results.append({"op": "pipeline", **res})
            else:
                raise ValueError(f"unknown op: {op}")
    except ValueError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
