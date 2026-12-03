"""Multipart/form-data body framer and case evaluator.

The framer implements RFC 2046 section 5.1.1 delimiter rules (line-start
boundaries, optional transport padding, ``--`` close marker and CRLF/LF
ownership) with a scanner that is invariant under arbitrary chunk boundaries.
The semantic layer implements the RFC 7578 field/charset rules and the
RFC 8187 ``filename*`` priority handled in :mod:`mpform.headers`.
"""
import base64
import binascii
import codecs
import hashlib

from .headers import (
    MultipartError,
    extract_boundary,
    parse_content_disposition,
    parse_mime_header_value,
    parse_part_headers,
)


class SchemaError(ValueError):
    """Error raised when a case document does not match the input schema."""


# ---------------------------------------------------------------------------
# RFC 2046 framing
# ---------------------------------------------------------------------------

def _iter_delimiters(body, marker):
    """Yield every *valid* boundary delimiter in ``body``, in order.

    A valid delimiter is the byte marker ``--<boundary>`` that starts a line
    (offset 0 or immediately after a LF, which covers CRLF as well) and is
    followed by either ``--`` (close delimiter) or optional SP/HTAB transport
    padding and then a CRLF/LF line ending (close delimiters may also end at
    EOF).  Tokens such as ``--<boundary>extra`` or inline occurrences are
    skipped.

    Yields ``(start, preceding_lb_start, line_end, is_close)`` where
    ``preceding_lb_start`` points at the CRLF/LF that precedes the marker and
    therefore belongs to the delimiter (equal to ``start`` for a marker at
    offset 0), and ``line_end`` is the offset just after the delimiter line
    ending.
    """
    n = len(body)
    mlen = len(marker)
    search = 0

    while True:
        p = body.find(marker, search)
        if p < 0:
            return

        # The boundary delimiter MUST occur at the beginning of a line.
        if p != 0 and body[p - 1:p] != b"\n":
            search = p + 1
            continue

        if p >= 2 and body[p - 2:p] == b"\r\n":
            lb_start = p - 2
        elif p >= 1 and body[p - 1:p] == b"\n":
            lb_start = p - 1
        else:
            lb_start = p

        q = p + mlen
        is_close = body[q:q + 2] == b"--"
        r = q + 2 if is_close else q

        # Optional transport padding (SP / HTAB) before the line ending.
        while r < n and body[r] in (0x20, 0x09):
            r += 1

        if body[r:r + 2] == b"\r\n":
            line_end = r + 2
        elif body[r:r + 1] == b"\n":
            line_end = r + 1
        elif is_close and r == n:
            line_end = r
        else:
            # Marker followed by something that is not a legal delimiter tail
            # (e.g. ``--boundaryextra``) -> this occurrence is body text.
            search = p + 1
            continue

        yield p, lb_start, line_end, is_close
        search = line_end


def frame_multipart(body, boundary, max_parts=64):
    """Split a complete multipart body into exact part blocks.

    Returns a list of ``bytes`` blocks, each containing the part header block
    followed by its ``\\r\\n\\r\\n`` (or ``\\n\\n``) separator and the exact
    part body (the single line break preceding the terminating boundary has
    been removed as delimiter-owned).  Raises ``MISSING_OPENING_BOUNDARY``,
    ``MISSING_CLOSING_BOUNDARY`` or ``TOO_MANY_PARTS``.
    """
    marker = b"--" + boundary.encode("ascii")
    delimiters = _iter_delimiters(body, marker)

    try:
        _first_start, _first_lb, header_start, first_close = next(delimiters)
    except StopIteration:
        raise MultipartError(
            "MISSING_OPENING_BOUNDARY",
            f"no line-start boundary delimiter for {boundary!r} found",
        )

    # A body whose first (and only) delimiter is the close marker has no parts.
    if first_close:
        return []

    blocks = []
    for _start, lb_start, line_end, is_close in delimiters:
        # The part body ends at the CRLF/LF that introduces this delimiter.
        blocks.append(bytes(body[header_start:lb_start]))
        if len(blocks) > max_parts:
            raise MultipartError(
                "TOO_MANY_PARTS",
                f"part count exceeds max_parts={max_parts}",
            )
        if is_close:
            return blocks
        # A normal delimiter line ends here; the next part's headers begin.
        header_start = line_end

    raise MultipartError(
        "MISSING_CLOSING_BOUNDARY",
        f"closing delimiter --{boundary}-- was not found before end of body",
    )


class MultipartStreamParser:
    """Incremental multipart framer.

    Chunks are appended with :meth:`feed`; :meth:`finish` runs the RFC 2046
    scanner over the reassembled buffer.  Because framing only depends on the
    byte stream, feeding the body in any chunk layout (including splits inside
    a boundary marker or the header/body separator) yields the same result as
    feeding it in one call.
    """

    def __init__(self, content_type, max_parts=64):
        self.boundary = extract_boundary(content_type)
        self.max_parts = max_parts
        self._buf = bytearray()

    def feed(self, chunk):
        if chunk is None:
            return
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError("feed() expects bytes-like chunks")
        self._buf.extend(chunk)

    def finish(self):
        """Return the list of exact part blocks (see :func:`frame_multipart`)."""
        return frame_multipart(bytes(self._buf), self.boundary, self.max_parts)


# ---------------------------------------------------------------------------
# Semantic assembly
# ---------------------------------------------------------------------------

def _split_header_body(block):
    crlf_pos = block.find(b"\r\n\r\n")
    lf_pos = block.find(b"\n\n")
    positions = [pos for pos in (crlf_pos, lf_pos) if pos >= 0]
    if not positions:
        raise MultipartError(
            "MALFORMED_HEADERS", "missing blank line separating headers and body"
        )
    sep_pos = min(positions)
    if sep_pos == crlf_pos:
        sep_len = 4
    else:
        sep_len = 2
    return block[:sep_pos], block[sep_pos + sep_len:]


def _decode_text(body_b, charset):
    try:
        return body_b.decode(charset, errors="strict")
    except LookupError:
        raise MultipartError("INVALID_CHARSET", f"unknown charset {charset!r}")
    except UnicodeDecodeError as exc:
        raise MultipartError(
            "DECODE_ERROR", f"strict decoding with charset {charset!r} failed: {exc}"
        )


def _part_charset(ct_raw):
    try:
        _main, params = parse_mime_header_value(ct_raw)
    except ValueError as exc:
        raise MultipartError(
            "MALFORMED_HEADERS", f"malformed Content-Type header {ct_raw!r}: {exc}"
        )
    for name, value in params:
        if name == "charset" and value is not None and value.strip():
            return value.strip()
    return None


def _assemble(boundary, raw_blocks, filename_policy="reject"):
    if filename_policy not in ("reject", "sanitize"):
        raise SchemaError(f"invalid filename_policy: {filename_policy!r}")

    parsed = []
    for block in raw_blocks:
        head_b, body_b = _split_header_body(block)
        headers = parse_part_headers(head_b)

        cd_values = headers.get("content-disposition")
        if not cd_values:
            raise MultipartError(
                "INVALID_DISPOSITION", "part is missing Content-Disposition header"
            )
        if len(cd_values) > 1:
            raise MultipartError(
                "MALFORMED_HEADERS", "duplicate Content-Disposition header in part"
            )
        cd = parse_content_disposition(cd_values[0], filename_policy)
        if not cd["name"]:
            raise MultipartError(
                "MISSING_FIELD_NAME",
                "part Content-Disposition has no non-empty name parameter",
            )

        ct_values = headers.get("content-type")
        ct_raw = ct_values[0] if ct_values else "text/plain"
        media_type = ct_raw.split(";", 1)[0].strip().lower()
        charset_param = _part_charset(ct_raw)

        is_file = cd["filename_source"] is not None
        parsed.append({
            "name": cd["name"],
            "filename": cd["filename"],
            "filename_source": cd["filename_source"],
            "content_type": media_type,
            "charset_param": charset_param,
            "headers": headers,
            "is_file": is_file,
            "body": body_b,
            "size": len(body_b),
            "sha256": hashlib.sha256(body_b).hexdigest(),
        })

    # RFC 7578 section 4.6: the first non-file ``_charset_`` field supplies the
    # form-wide default charset.  It may arrive after the fields it governs, so
    # resolution happens in a second pass over the already-framed parts.
    default_charset = "utf-8"
    for part in parsed:
        if part["is_file"] or part["name"] != "_charset_":
            continue
        raw_cs = part["body"].strip(b" \t\r\n")
        try:
            charset_name = raw_cs.decode("ascii").strip()
        except UnicodeDecodeError:
            raise MultipartError(
                "INVALID_CHARSET", "_charset_ value must be an ASCII charset name"
            )
        try:
            codecs.lookup(charset_name)
        except LookupError:
            raise MultipartError(
                "INVALID_CHARSET", f"unknown _charset_ codec {charset_name!r}"
            )
        default_charset = charset_name.lower()
        break

    fields = {}
    parts = []
    for part in parsed:
        if part["is_file"]:
            text_value = None
            charset_out = None
        else:
            if part["charset_param"]:
                # An explicit per-part charset always wins.
                charset_out = part["charset_param"].lower()
                text_value = _decode_text(part["body"], part["charset_param"])
            else:
                text_value = _decode_text(part["body"], default_charset)
                charset_out = default_charset
            # Every non-file part contributes to fields, in arrival order.
            fields.setdefault(part["name"], []).append(text_value)

        parts.append({
            "name": part["name"],
            "filename": part["filename"],
            "filename_source": part["filename_source"],
            "content_type": part["content_type"],
            "charset": charset_out,
            "headers": part["headers"],
            "is_file": part["is_file"],
            "size": part["size"],
            "text": text_value,
            "sha256": part["sha256"],
        })

    return {
        "boundary": boundary,
        "default_charset": default_charset,
        "part_count": len(parts),
        "fields": fields,
        "parts": parts,
    }


def parse_multipart(content_type, body, filename_policy="reject", max_parts=64):
    """Parse a complete multipart/form-data body (bytes or str)."""
    parser = MultipartStreamParser(content_type, max_parts=max_parts)
    parser.feed(body)
    blocks = parser.finish()
    return _assemble(parser.boundary, blocks, filename_policy=filename_policy)


def parse_multipart_chunks(content_type, chunks, filename_policy="reject", max_parts=64):
    """Feed ``chunks`` incrementally to :class:`MultipartStreamParser`.

    The result is identical to parsing the concatenation of all chunks with
    :func:`parse_multipart`.
    """
    parser = MultipartStreamParser(content_type, max_parts=max_parts)
    for chunk in chunks:
        parser.feed(chunk)
    blocks = parser.finish()
    return _assemble(parser.boundary, blocks, filename_policy=filename_policy)


# ---------------------------------------------------------------------------
# Case / operation evaluation (JSON fixture contract)
# ---------------------------------------------------------------------------

def _b64decode_strict(value, where):
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SchemaError(f"{where} is not valid base64: {exc}")


def validate_case(case):
    """Validate the JSON case schema described in ``README.md``.

    Raises :class:`SchemaError` with a human-readable message on any violation.
    """
    if not isinstance(case, dict):
        raise SchemaError("case must be a JSON object")

    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        raise SchemaError("'operations' must be a non-empty list")

    for index, op in enumerate(operations):
        where = f"operations[{index}]"
        if not isinstance(op, dict):
            raise SchemaError(f"{where} must be an object")

        kind = op.get("op")
        if kind not in ("parse", "parse_chunks"):
            raise SchemaError(f"{where}.op must be 'parse' or 'parse_chunks'")

        content_type = op.get("content_type")
        if not isinstance(content_type, str) or not content_type:
            raise SchemaError(f"{where}.content_type must be a non-empty string")

        policy = op.get("filename_policy", "reject")
        if policy not in ("reject", "sanitize"):
            raise SchemaError(
                f"{where}.filename_policy must be 'reject' or 'sanitize'"
            )

        max_parts = op.get("max_parts", 64)
        if isinstance(max_parts, bool) or not isinstance(max_parts, int) or max_parts < 1:
            raise SchemaError(f"{where}.max_parts must be a positive integer")

        if kind == "parse":
            has_b64 = "body_b64" in op
            has_text = "body_text" in op
            if has_b64 and has_text:
                raise SchemaError(f"{where}: provide exactly one of body_b64/body_text")
            if not has_b64 and not has_text:
                raise SchemaError(f"{where}: missing body_b64 or body_text")
            if has_b64:
                if not isinstance(op["body_b64"], str):
                    raise SchemaError(f"{where}.body_b64 must be a string")
                _b64decode_strict(op["body_b64"], f"{where}.body_b64")
            if has_text and not isinstance(op["body_text"], str):
                raise SchemaError(f"{where}.body_text must be a string")
        else:
            chunks = op.get("chunks_b64")
            if not isinstance(chunks, list) or not chunks:
                raise SchemaError(f"{where}.chunks_b64 must be a non-empty list")
            for chunk_index, chunk in enumerate(chunks):
                if not isinstance(chunk, str):
                    raise SchemaError(
                        f"{where}.chunks_b64[{chunk_index}] must be a string"
                    )
                _b64decode_strict(
                    chunk, f"{where}.chunks_b64[{chunk_index}]"
                )


def evaluate_operation(item):
    """Evaluate one parsed operation dict, returning the result envelope."""
    op = item.get("op") if isinstance(item, dict) else None
    try:
        if op == "parse":
            if "body_b64" in item:
                body = _b64decode_strict(item["body_b64"], "body_b64")
            else:
                body = item["body_text"].encode("utf-8")
            result = parse_multipart(
                item.get("content_type", ""),
                body,
                filename_policy=item.get("filename_policy", "reject"),
                max_parts=item.get("max_parts", 64),
            )
        elif op == "parse_chunks":
            chunks = [
                _b64decode_strict(chunk, f"chunks_b64[{i}]")
                for i, chunk in enumerate(item["chunks_b64"])
            ]
            result = parse_multipart_chunks(
                item.get("content_type", ""),
                chunks,
                filename_policy=item.get("filename_policy", "reject"),
                max_parts=item.get("max_parts", 64),
            )
        else:
            raise SchemaError(f"unknown op: {op!r}")

        return {
            "op": op,
            "ok": True,
            "error_code": None,
            "error": None,
            **result,
        }
    except MultipartError as exc:
        return {
            "op": op,
            "ok": False,
            "error_code": exc.code,
            "error": str(exc),
            "boundary": None,
            "default_charset": None,
            "part_count": 0,
            "fields": {},
            "parts": [],
        }


def evaluate_case(case, default_name="case"):
    """Validate and evaluate a full fixture case document."""
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    try:
        validate_case(case)
        results = [evaluate_operation(op) for op in case["operations"]]
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:  # schema / decode failures invalidate the whole case
        return {"name": name, "valid": False, "error": str(exc), "results": []}
