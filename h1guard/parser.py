"""RFC 9112 strict HTTP/1.1 request-line / header framing parser.

This module enforces strict wire-format framing (CRLF line endings, no
obs-fold, token-level request line and field names) and the RFC 9112
section 6 request smuggling guards around Host, Content-Length and
Transfer-Encoding.  Chunked body decoding lives in h1guard.chunked.
"""
import base64
import re

# RFC 5234 / RFC 9110 tchar (VCHAR subset allowed in tokens).
_TCHAR = frozenset(
    b"!#$%&'*+-.^_`|~"
    b"0123456789"
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    b"abcdefghijklmnopqrstuvwxyz"
)
# Field values forbid HT, NUL and the rest of the C0 range plus DEL.
_FORBIDDEN_VALUE_BYTES = set(range(0x00, 0x09)) | set(range(0x0A, 0x20)) | {0x7F}

_HTTP_VERSION_RE = re.compile(rb"^HTTP/[0-9]\.[0-9]$")
_HOSTNAME_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_IPV4_RE = re.compile(r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}$")

_ALLOWED_TE_CODINGS = frozenset({"chunked", "gzip", "deflate", "compress"})


class HTTPGuardError(ValueError):
    """Raised on rejected HTTP/1.1 requests with an HTTP status code."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _reject(exc):
    """Normalize an HTTPGuardError into the rejection result dict."""
    return {"ok": False, "status": exc.status, "error": exc.message}


def _read_strict_line(data, pos):
    """Read one framing line terminated by exactly CRLF.

    Bare LF and any stray CR not immediately followed by LF are framing
    violations per RFC 9112 section 2.2.  Returns (line, next_pos).
    """
    lf = data.find(b"\n", pos)
    if lf == -1:
        raise HTTPGuardError(400, "incomplete request: line not terminated by CRLF")
    if lf == pos or data[lf - 1] != 0x0D:
        raise HTTPGuardError(400, "bare LF in framing line: strict CRLF required")
    line = data[pos:lf - 1]
    if b"\r" in line:
        raise HTTPGuardError(400, "bare CR in framing line: strict CRLF required")
    return line, lf + 1


def _parse_request_line(line):
    """Validate method SP request-target SP HTTP-version (RFC 9112 section 3)."""
    parts = line.split(b" ")
    if len(parts) != 3 or any(not p for p in parts):
        raise HTTPGuardError(400, "request line must be method SP request-target SP HTTP-version")
    method_b, target_b, version_b = parts
    if any(ch not in _TCHAR for ch in method_b):
        raise HTTPGuardError(400, "invalid method token in request line")
    if any(ch < 0x21 or ch > 0x7E for ch in target_b):
        raise HTTPGuardError(400, "request-target must be non-empty visible ASCII")
    if not _HTTP_VERSION_RE.match(version_b):
        raise HTTPGuardError(400, "malformed HTTP version in request line")
    if version_b != b"HTTP/1.1":
        raise HTTPGuardError(505, "only HTTP/1.1 is supported")
    return method_b.decode("ascii"), target_b.decode("latin-1"), version_b.decode("ascii")


def _parse_field_line(line):
    """Parse one header/trailer field line under strict RFC 9112 section 5."""
    if not line:
        raise HTTPGuardError(400, "malformed header line: empty field line")
    if line[0] in (0x20, 0x09):
        raise HTTPGuardError(400, "obs-fold continuation lines are forbidden")
    colon = line.find(b":")
    if colon <= 0:
        raise HTTPGuardError(400, "malformed header line: missing field name")
    name_b = line[:colon]
    if any(ch not in _TCHAR for ch in name_b):
        raise HTTPGuardError(400, "whitespace or invalid characters before ':' in field name")
    value_b = line[colon + 1:]
    # Strip leading/trailing OWS (SP / HTAB) only.
    value_b = value_b.strip(b" \t")
    if any(ch in _FORBIDDEN_VALUE_BYTES for ch in value_b):
        raise HTTPGuardError(400, "header value contains forbidden control character")
    return name_b.decode("ascii").lower(), value_b.decode("latin-1")


def _collect_headers(data, pos):
    """Consume a header block up to and including its empty terminator line."""
    headers = {}
    order = []
    while True:
        line, pos = _read_strict_line(data, pos)
        if not line:
            break
        name, value = _parse_field_line(line)
        if name not in headers:
            headers[name] = []
            order.append(name)
        headers[name].append(value)
    return headers, order, pos


def _validate_port(port):
    if not port.isdigit():
        raise HTTPGuardError(400, "invalid Host: port must be numeric")
    if int(port) > 65535:
        raise HTTPGuardError(400, "invalid Host: port out of range")


def _validate_host(values):
    """RFC 9112 section 3.2: exactly one Host with valid host[:port] syntax."""
    if len(values) != 1:
        raise HTTPGuardError(400, "HTTP/1.1 requests require exactly one Host header")
    host = values[0]
    if not host:
        raise HTTPGuardError(400, "empty Host header")
    if any(ch in host for ch in (" ", "\t", "@", "/")):
        raise HTTPGuardError(400, "invalid Host: whitespace, '@' or '/' not allowed")
    if host.startswith("["):
        end = host.find("]")
        if end == -1 or end == 1:
            raise HTTPGuardError(400, "invalid Host: malformed IPv6 literal")
        rest = host[end + 1:]
        if rest and not rest.startswith(":"):
            raise HTTPGuardError(400, "invalid Host: malformed authority after IP-literal")
        if rest:
            _validate_port(rest[1:])
        return host
    if host.count(":") > 1:
        raise HTTPGuardError(400, "invalid Host: IPv6 literals must be bracketed")
    hostname, _, port = host.partition(":")
    if not hostname:
        raise HTTPGuardError(400, "invalid Host: empty host name")
    if _IPV4_RE.match(hostname):
        if any(int(octet) > 255 for octet in hostname.split(".")):
            raise HTTPGuardError(400, "invalid Host: IPv4 octet out of range")
    else:
        for label in hostname.split("."):
            if not _HOSTNAME_LABEL_RE.match(label):
                raise HTTPGuardError(400, "invalid Host: malformed reg-name")
    if port:
        _validate_port(port)
    return host


def _parse_content_length(values):
    """Strict multi-Content-Length consistency check (RFC 9112 section 6.3)."""
    lengths = []
    for raw in values:
        for item in raw.split(","):
            item = item.strip(" \t")
            if not item or not item.isdigit():
                raise HTTPGuardError(400, "invalid Content-Length value")
            lengths.append(int(item))
    if not lengths:
        raise HTTPGuardError(400, "empty Content-Length header")
    first = lengths[0]
    if any(value != first for value in lengths[1:]):
        raise HTTPGuardError(400, "conflicting Content-Length values")
    return first


def _parse_transfer_encoding(values):
    """Validate the TE coding chain: known codings, chunked once and last."""
    codings = []
    for raw in values:
        for item in raw.split(","):
            coding = item.strip(" \t").lower()
            if not coding:
                raise HTTPGuardError(400, "empty transfer-coding in Transfer-Encoding")
            codings.append(coding)
    if not codings:
        raise HTTPGuardError(400, "empty Transfer-Encoding header")
    if any(coding not in _ALLOWED_TE_CODINGS for coding in codings):
        raise HTTPGuardError(400, "unsupported transfer-coding in Transfer-Encoding")
    if codings.count("chunked") != 1 or codings[-1] != "chunked":
        raise HTTPGuardError(
            400, "chunked must appear exactly once and be the final transfer-coding"
        )
    return codings


def _decode_text(body):
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_http1_request(raw_bytes, max_body_bytes=65536):
    """Parse one strict RFC 9112 HTTP/1.1 request from raw_bytes.

    Always returns a result dict; rejections carry ok=False with an HTTP
    status (400 / 413 / 505) and a non-empty error message.
    """
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        return {"ok": False, "status": 400, "error": "raw request must be bytes or str"}
    raw_bytes = bytes(raw_bytes)
    try:
        line, pos = _read_strict_line(raw_bytes, 0)
        method, target, version = _parse_request_line(line)
        headers, _order, pos = _collect_headers(raw_bytes, pos)

        if "host" not in headers:
            raise HTTPGuardError(400, "HTTP/1.1 requests require exactly one Host header")
        host = _validate_host(headers["host"])

        has_cl = "content-length" in headers
        has_te = "transfer-encoding" in headers
        if has_cl and has_te:
            raise HTTPGuardError(
                400,
                "request must not carry both Transfer-Encoding and Content-Length",
            )

        body = b""
        chunks = []
        trailers = {}
        framing = "none"
        content_length = None
        transfer_encodings = []

        if has_te:
            framing = "chunked"
            transfer_encodings = _parse_transfer_encoding(headers["transfer-encoding"])
            from .chunked import decode_chunked_body

            decoded = decode_chunked_body(raw_bytes, pos, max_body_bytes)
            body = decoded["body"]
            chunks = decoded["chunks"]
            trailers = decoded["trailers"]
            pos = decoded["consumed"]
        elif has_cl:
            framing = "content_length"
            content_length = _parse_content_length(headers["content-length"])
            if content_length > max_body_bytes:
                raise HTTPGuardError(413, "request body exceeds max_body_bytes")
            if len(raw_bytes) - pos < content_length:
                raise HTTPGuardError(400, "truncated request body: fewer bytes than Content-Length")
            body = raw_bytes[pos:pos + content_length]
            pos += content_length

        merged = {name: list(values) for name, values in headers.items()}
        for name, values in trailers.items():
            merged.setdefault(name, []).extend(values)

        return {
            "ok": True,
            "status": 200,
            "method": method,
            "target": target,
            "version": version,
            "host": host,
            "framing": framing,
            "transfer_encodings": transfer_encodings,
            "content_length": content_length,
            "headers": {name: list(values) for name, values in headers.items()},
            "trailers": {name: list(values) for name, values in trailers.items()},
            "merged_headers": merged,
            "body_b64": base64.b64encode(body).decode("ascii"),
            "body_text": _decode_text(body),
            "body_length": len(body),
            "chunks": chunks,
            "consumed_bytes": pos,
            "trailing_bytes": len(raw_bytes) - pos,
            "error": None,
        }
    except HTTPGuardError as exc:
        return _reject(exc)


def parse_http1_pipeline(raw_bytes, max_body_bytes=65536):
    """Split a connection-level byte stream into back-to-back requests."""
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        return {
            "ok": False,
            "requests": [{"ok": False, "status": 400, "error": "raw stream must be bytes or str"}],
        }
    raw_bytes = bytes(raw_bytes)
    if not raw_bytes:
        return {
            "ok": False,
            "requests": [{"ok": False, "status": 400, "error": "empty request stream"}],
        }

    requests = []
    pos = 0
    ok = True
    total = len(raw_bytes)
    while pos < total:
        result = parse_http1_request(raw_bytes[pos:], max_body_bytes=max_body_bytes)
        requests.append(result)
        if not result["ok"]:
            ok = False
            break
        pos += result["consumed_bytes"]
    return {"ok": ok, "requests": requests}
