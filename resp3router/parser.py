"""Streaming parser/router for the Redis RESP2 and RESP3 protocols.

The module deliberately has no third-party dependencies.  ``parse_stream``
consumes the complete byte stream produced by a Redis connection and emits a
JSON-friendly description of every top-level frame.  It implements the full
RESP3 type set, including the streaming variants, attributes and push frames,
as well as Redis-style inline commands.
"""
import base64
import re


# RESP integers are signed 64 bit values.  Big numbers use the ``(`` prefix.
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1

_NUMBER_RE = re.compile(rb"-?[0-9]+\Z")
_BIG_NUMBER_RE = re.compile(rb"(?:-|\+)?[0-9]+\Z")
_DOUBLE_RE = re.compile(
    rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z"
)

# Prefixes which introduce a RESP value.  ``;`` and ``.`` are chunk/map
# terminators and are only legal while parsing a streamed aggregate.
_RESP_PREFIXES = frozenset(b"+-:$*_,#(%=!~>|")
_STREAM_TERMINATORS = frozenset(b";.")

_INLINE_SPACE = b" \t\r\n\v\f"
_HEX_DIGITS = b"0123456789abcdefABCDEF"
_MAX_DIGITS = 32

# Every RESP value occupies at least three bytes (the shortest is ``_\r\n``),
# so a count larger than this bound cannot be satisfied by the remaining input.
_MIN_VALUE_BYTES = 3


class RespError(ValueError):
    """Raised on protocol parsing errors."""


# ---------------------------------------------------------------------------
# Low level helpers


def _read_line(buf, pos, context="line"):
    end = buf.find(b"\r\n", pos)
    if end == -1:
        raise RespError("Missing CRLF at offset %d (%s)" % (pos, context))
    return buf[pos:end], end + 2


def _read_inline_line(buf, pos):
    """Read an inline command line, which Redis terminates with \\r\\n or \\n."""
    end = buf.find(b"\n", pos)
    if end == -1:
        raise RespError("Missing newline at offset %d (inline command)" % (pos,))
    line = buf[pos:end]
    if line.endswith(b"\r"):
        line = line[:-1]
    return line, end + 1


def _to_int(digits, context):
    """Convert a validated digit string, refusing absurd lengths."""
    if len(digits) > _MAX_DIGITS:
        raise RespError("Invalid %s value (too many digits): %r" % (context, digits[:16] + b"..."))
    return int(digits)


def _read_length(buf, pos, context):
    """Read a length/count line.

    ``-1`` mirrors the RESP2 null bulk/array spelling and is returned as
    ``None``.  ``?`` is returned as ``-2`` to select the streamed variant.
    Every other negative value is a protocol error.
    """
    line, pos = _read_line(buf, pos, context=context)
    if line == b"?":
        return -2, pos
    if not _NUMBER_RE.fullmatch(line):
        raise RespError("Invalid %s value: %r" % (context, line))
    value = _to_int(line, context)
    if value == -1:
        return None, pos
    if value < -1:
        raise RespError("Invalid negative %s: %d" % (context, value))
    return value, pos


def _check_capacity(buf, pos, elements):
    """Reject an element count that cannot fit in the remaining input."""
    if elements > (len(buf) - pos) // _MIN_VALUE_BYTES:
        raise RespError(
            "Truncated input: %d requested elements cannot fit in %d remaining bytes"
            % (elements, len(buf) - pos)
        )


def _decode_utf8(raw, what):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RespError("%s is not valid UTF-8: %s" % (what, exc)) from exc


def _text_value(raw):
    """Represent a bulk payload, falling back to Base64 for binary data."""
    try:
        return {"value": raw.decode("utf-8")}
    except UnicodeDecodeError:
        return {"value_b64": base64.b64encode(raw).decode("ascii")}


def _expect_crlf(buf, pos, context):
    if buf[pos : pos + 2] != b"\r\n":
        raise RespError("Missing CRLF after %s at offset %d" % (context, pos))
    return pos + 2


def _parse_error_fields(raw, error_type):
    text = _decode_utf8(raw, error_type)
    code, sep, message = text.partition(" ")
    return {
        "type": error_type,
        "code": code,
        "message": message if sep else "",
        "raw": text,
    }


def _parse_integer_line(buf, pos):
    line, pos = _read_line(buf, pos, context="integer")
    if not _NUMBER_RE.fullmatch(line):
        raise RespError("Invalid integer value: %r" % (line,))
    value = _to_int(line, "integer")
    if not (_INT64_MIN <= value <= _INT64_MAX):
        raise RespError("Integer out of signed 64 bit range: %r" % (line,))
    return {"type": "integer", "value": value}, pos


def _parse_double_line(buf, pos):
    line, pos = _read_line(buf, pos, context="double")
    lowered = line.lower()
    if lowered in (b"inf", b"+inf"):
        value = "inf"
    elif lowered == b"-inf":
        value = "-inf"
    elif lowered == b"nan":
        value = "nan"
    elif _DOUBLE_RE.fullmatch(line):
        number = float(line)
        if number == float("inf"):
            value = "inf"
        elif number == float("-inf"):
            value = "-inf"
        else:
            # JSON has a single zero and the output contract requires -0.0 -> 0.0.
            if number == 0.0:
                number = 0.0
            value = number
    else:
        raise RespError("Invalid double value: %r" % (line,))
    return {"type": "double", "value": value}, pos


def _parse_boolean_line(buf, pos):
    line, pos = _read_line(buf, pos, context="boolean")
    if line == b"t":
        value = True
    elif line == b"f":
        value = False
    else:
        raise RespError("Invalid boolean value: %r" % (line,))
    return {"type": "boolean", "value": value}, pos


def _parse_big_number_line(buf, pos):
    line, pos = _read_line(buf, pos, context="big number")
    if not _BIG_NUMBER_RE.fullmatch(line):
        raise RespError("Invalid big number value: %r" % (line,))
    return {"type": "big_number", "value": _decode_utf8(line, "big number")}, pos


def _parse_verbatim(buf, pos):
    length, pos = _read_length(buf, pos, context="verbatim string length")
    if length is None or length == -2:
        raise RespError("Invalid verbatim string length")
    if length < 4:
        raise RespError("Verbatim string must contain a 3 byte format and ':'")
    end = pos + length
    if end + 2 > len(buf):
        raise RespError("Truncated verbatim string")
    payload = buf[pos:end]
    end = _expect_crlf(buf, end, context="verbatim string")
    if payload[3:4] != b":":
        raise RespError("Verbatim string format must be followed by ':'")
    fmt = _decode_utf8(payload[:3], "verbatim string format")
    return {
        "type": "verbatim_string",
        "format": fmt,
        "value": _decode_utf8(payload[4:], "verbatim string"),
    }, end


def _parse_blob_error(buf, pos):
    length, pos = _read_length(buf, pos, context="blob error length")
    if length is None or length == -2:
        raise RespError("Invalid blob error length")
    end = pos + length
    if end + 2 > len(buf):
        raise RespError("Truncated blob error")
    payload = buf[pos:end]
    end = _expect_crlf(buf, end, context="blob error")
    return _parse_error_fields(payload, "blob_error"), end


def _parse_streamed_string(buf, pos):
    chunks = []
    while True:
        line, pos = _read_line(buf, pos, context="streamed string chunk")
        if not line.startswith(b";"):
            raise RespError("Streamed string chunk must start with ';': %r" % (line,))
        length_text = line[1:]
        if not _NUMBER_RE.fullmatch(length_text):
            raise RespError("Invalid streamed string chunk length: %r" % (line,))
        length = _to_int(length_text, "streamed string chunk length")
        if length < 0:
            raise RespError(
                "Invalid negative streamed string chunk length: %d" % (length,)
            )
        if length == 0:
            break
        end = pos + length
        if end + 2 > len(buf):
            raise RespError("Truncated streamed string chunk")
        chunks.append(buf[pos:end])
        pos = _expect_crlf(buf, end, context="streamed string chunk")
    node = {"type": "bulk_string", "streamed": True}
    node.update(_text_value(b"".join(chunks)))
    return node, pos


def _parse_aggregate(buf, pos, prefix, count):
    """Parse a non-streamed array, set or map."""
    if prefix == b"*":
        kind, field = "array", "items"
        child_count = count
    elif prefix == b"~":
        kind, field = "set", "items"
        child_count = count
    else:  # b"%"
        kind, field = "map", "entries"
        child_count = count * 2

    items = []
    for _ in range(child_count):
        item, pos = _parse_value(buf, pos)
        items.append(item)
    if kind == "map":
        entries = [[items[i], items[i + 1]] for i in range(0, len(items), 2)]
        return {"type": "map", "entries": entries}, pos
    return {"type": kind, field: items}, pos


def _parse_streamed_aggregate(buf, pos, prefix):
    kind = "array" if prefix == b"*" else "set"
    items = []
    while True:
        if pos >= len(buf):
            raise RespError("Unterminated streamed %s" % (kind,))
        if buf[pos : pos + 1] == b".":
            line, pos = _read_line(buf, pos, context="streamed %s terminator" % kind)
            if line != b".":
                raise RespError("Invalid streamed %s terminator: %r" % (kind, line))
            break
        if buf[pos] in _STREAM_TERMINATORS:
            raise RespError("Unexpected stream control frame in streamed %s" % (kind,))
        item, pos = _parse_value(buf, pos)
        items.append(item)
    return {"type": kind, "items": items, "streamed": True}, pos


def _parse_streamed_map(buf, pos):
    entries = []
    while True:
        if pos >= len(buf):
            raise RespError("Unterminated streamed map")
        if buf[pos : pos + 1] == b".":
            line, pos = _read_line(buf, pos, context="streamed map terminator")
            if line != b".":
                raise RespError("Invalid streamed map terminator: %r" % (line,))
            break
        if buf[pos] in _STREAM_TERMINATORS:
            raise RespError("Unexpected stream control frame in streamed map")
        key, pos = _parse_value(buf, pos)
        if pos >= len(buf) or buf[pos : pos + 1] == b".":
            raise RespError("Streamed map has a key without a value")
        value, pos = _parse_value(buf, pos)
        entries.append([key, value])
    return {"type": "map", "entries": entries, "streamed": True}, pos


def _parse_attributes(buf, pos):
    count, pos = _read_length(buf, pos, context="attribute count")
    if count is None or count == -2:
        raise RespError("Invalid attribute count")
    _check_capacity(buf, pos, count * 2)
    attrs = []
    for _ in range(count):
        key, pos = _parse_value(buf, pos)
        value, pos = _parse_value(buf, pos)
        attrs.append([key, value])
    return attrs, pos


def _attach_attributes(node, attrs):
    if not attrs:
        return
    existing = node.get("attributes")
    if existing:
        node["attributes"] = [list(pair) for pair in attrs] + existing
    else:
        node["attributes"] = [list(pair) for pair in attrs]


def _parse_value(buf, pos):
    if pos >= len(buf):
        raise RespError("Unexpected end of stream")
    prefix = buf[pos : pos + 1]
    if prefix[0] not in _RESP_PREFIXES:
        if prefix[0] in _STREAM_TERMINATORS:
            raise RespError("Unexpected stream terminator at offset %d" % (pos,))
        raise RespError("Unsupported RESP prefix at offset %d: %r" % (pos, prefix))

    if prefix == b"|":
        attrs, pos = _parse_attributes(buf, pos + 1)
        # The spec allows several attribute frames before the actual reply;
        # they are merged and attached to that reply (never emitted alone).
        while pos < len(buf) and buf[pos : pos + 1] == b"|":
            more, pos = _parse_attributes(buf, pos + 1)
            attrs.extend(more)
        if pos >= len(buf):
            raise RespError("Attribute frame is not followed by a target reply")
        target, pos = _parse_value(buf, pos)
        _attach_attributes(target, attrs)
        return target, pos

    if prefix == b"+":
        line, pos = _read_line(buf, pos + 1, context="simple string")
        return {"type": "simple_string", "value": _decode_utf8(line, "simple string")}, pos
    if prefix == b"-":
        line, pos = _read_line(buf, pos + 1, context="simple error")
        return _parse_error_fields(line, "simple_error"), pos
    if prefix == b":":
        return _parse_integer_line(buf, pos + 1)
    if prefix == b"_":
        line, pos = _read_line(buf, pos + 1, context="null")
        if line != b"":
            raise RespError("Invalid null frame: %r" % (line,))
        return {"type": "null"}, pos
    if prefix == b",":
        return _parse_double_line(buf, pos + 1)
    if prefix == b"#":
        return _parse_boolean_line(buf, pos + 1)
    if prefix == b"(":
        return _parse_big_number_line(buf, pos + 1)
    if prefix == b"$":
        length, pos = _read_length(buf, pos + 1, context="bulk string length")
        if length == -2:
            return _parse_streamed_string(buf, pos)
        if length is None:
            return {"type": "null"}, pos
        end = pos + length
        if end + 2 > len(buf):
            raise RespError("Truncated bulk string")
        payload = buf[pos:end]
        pos = _expect_crlf(buf, end, context="bulk string")
        node = {"type": "bulk_string"}
        node.update(_text_value(payload))
        return node, pos
    if prefix == b"=":
        return _parse_verbatim(buf, pos + 1)
    if prefix == b"!":
        return _parse_blob_error(buf, pos + 1)
    if prefix == b"*":
        count, pos = _read_length(buf, pos + 1, context="array length")
        if count == -2:
            return _parse_streamed_aggregate(buf, pos, prefix)
        if count is None:
            return {"type": "null"}, pos
        _check_capacity(buf, pos, count)
        return _parse_aggregate(buf, pos, prefix, count)
    if prefix == b"~":
        count, pos = _read_length(buf, pos + 1, context="set length")
        if count == -2:
            return _parse_streamed_aggregate(buf, pos, prefix)
        if count is None:
            raise RespError("A set cannot use the RESP2 null-array spelling")
        _check_capacity(buf, pos, count)
        return _parse_aggregate(buf, pos, prefix, count)
    if prefix == b"%":
        count, pos = _read_length(buf, pos + 1, context="map length")
        if count == -2:
            return _parse_streamed_map(buf, pos)
        if count is None:
            raise RespError("A map cannot use the RESP2 null-array spelling")
        _check_capacity(buf, pos, count * 2)
        return _parse_aggregate(buf, pos, prefix, count)
    if prefix == b">":
        return _parse_push(buf, pos + 1)
    raise RespError("Unsupported RESP prefix: %r" % (prefix,))  # pragma: no cover


def _parse_push(buf, pos):
    count, pos = _read_length(buf, pos, context="push length")
    if count is None or count == -2:
        raise RespError("Invalid push length")
    if count == 0:
        raise RespError("A push frame must contain at least its kind")
    _check_capacity(buf, pos, count)
    items = []
    for _ in range(count):
        item, pos = _parse_value(buf, pos)
        items.append(item)
    first = items[0]
    if first.get("type") not in ("simple_string", "bulk_string") or "value" not in first:
        raise RespError("The first push item must be a text string")
    return {"type": "push", "kind": first["value"], "items": items}, pos


# ---------------------------------------------------------------------------
# Inline commands (Redis sdssplitargs rules)


def _is_inline_space(byte):
    return byte in _INLINE_SPACE


def _split_inline(line):
    """Split an inline command line using Redis' sdssplitargs semantics."""
    args = []
    i, n = 0, len(line)
    while True:
        while i < n and _is_inline_space(line[i]):
            i += 1
        if i >= n:
            break

        current = bytearray()
        in_double = in_single = False
        while i < n:
            ch = line[i]
            if in_double:
                if ch == 0x5C:  # backslash
                    if i + 1 >= n:
                        raise RespError("Unbalanced quotes in inline command")
                    nxt = line[i + 1]
                    if (
                        nxt == 0x78
                        and i + 3 < n
                        and line[i + 2] in _HEX_DIGITS
                        and line[i + 3] in _HEX_DIGITS
                    ):
                        current.append(int(bytes(line[i + 2 : i + 4]), 16))
                        i += 4
                        continue
                    escapes = {
                        ord("n"): 0x0A,
                        ord("r"): 0x0D,
                        ord("t"): 0x09,
                        ord("b"): 0x08,
                        ord("a"): 0x07,
                    }
                    current.append(escapes.get(nxt, nxt))
                    i += 2
                    continue
                if ch == 0x22:  # double quote
                    i += 1
                    if i < n and not _is_inline_space(line[i]):
                        raise RespError("Unbalanced quotes in inline command")
                    break
                current.append(ch)
                i += 1
            elif in_single:
                if ch == 0x5C and i + 1 < n and line[i + 1] == 0x27:  # \'
                    current.append(0x27)
                    i += 2
                    continue
                if ch == 0x27:  # single quote
                    i += 1
                    if i < n and not _is_inline_space(line[i]):
                        raise RespError("Unbalanced quotes in inline command")
                    break
                current.append(ch)
                i += 1
            else:
                if _is_inline_space(ch):
                    break
                if ch == 0x22:
                    in_double = True
                    i += 1
                elif ch == 0x27:
                    in_single = True
                    i += 1
                else:
                    current.append(ch)
                    i += 1
        else:
            if in_double or in_single:
                raise RespError("Unbalanced quotes in inline command")

        args.append(bytes(current))
    return args


def _build_inline_command(raw_args):
    if not raw_args:
        raise RespError("Empty inline command")
    try:
        command = raw_args[0].decode("utf-8").upper()
        args = [arg.decode("utf-8") for arg in raw_args[1:]]
    except UnicodeDecodeError as exc:
        raise RespError("Inline command is not valid UTF-8: %s" % (exc,)) from exc
    if not command:
        raise RespError("Empty inline command name")
    return {"type": "inline_command", "command": command, "args": args}


# ---------------------------------------------------------------------------
# Public entry points


def parse_stream(data):
    """Parse a complete RESP byte stream.

    Top-level push frames and inline commands are routed into their own
    collections while still appearing in ``frames``.  Attributes are always
    folded into the frame they precede and never appear as standalone frames.
    """
    if isinstance(data, str):
        buf = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray, memoryview)):
        buf = bytes(data)
    else:
        raise RespError("RESP input must be str or bytes-like")

    try:
        return _parse_stream_buffer(buf)
    except RecursionError:
        # Pathologically nested aggregates must fail as a protocol error,
        # not leak an interpreter exception to callers.
        raise RespError("Nesting depth exceeded while parsing RESP stream") from None


def _parse_stream_buffer(buf):
    frames = []
    replies = []
    pushes = []
    inline_commands = []

    pos = 0
    while pos < len(buf):
        first = buf[pos : pos + 1]
        if first[0] in _RESP_PREFIXES:
            frame, pos = _parse_value(buf, pos)
        elif first[0] in _STREAM_TERMINATORS:
            raise RespError("Unexpected stream terminator at offset %d" % (pos,))
        else:
            # Anything else begins an inline command line.  Empty and
            # whitespace-only lines are silently ignored by Redis.
            line, pos = _read_inline_line(buf, pos)
            raw_args = _split_inline(line)
            if not raw_args:
                continue
            frame = _build_inline_command(raw_args)

        frames.append(frame)
        ftype = frame.get("type")
        if ftype == "push":
            pushes.append(frame)
        elif ftype == "inline_command":
            inline_commands.append(frame)
        else:
            replies.append(frame)

    return {
        "valid": True,
        "error": None,
        "frame_count": len(frames),
        "frames": frames,
        "replies": replies,
        "pushes": pushes,
        "inline_commands": inline_commands,
    }


def evaluate_case(case):
    name = str(case.get("name") or "unnamed")
    try:
        if "raw_b64" in case:
            encoded = case["raw_b64"]
            if not isinstance(encoded, str):
                raise RespError("'raw_b64' must be a string")
            wire = base64.b64decode(encoded, validate=True)
        elif "raw" in case:
            raw = case["raw"]
            if not isinstance(raw, str):
                raise RespError("'raw' must be a string")
            wire = raw.encode("utf-8")
        else:
            raise RespError("Case must provide 'raw' or 'raw_b64'")
        res = parse_stream(wire)
        return {"name": name, **res}
    except Exception as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "frame_count": 0,
            "frames": [],
            "replies": [],
            "pushes": [],
            "inline_commands": [],
        }
