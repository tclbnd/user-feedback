"""Basic RESP2 stream parser."""
import base64


class RespError(ValueError):
    """Raised on protocol parsing errors."""


def _read_line(buf, pos):
    end = buf.find(b"\r\n", pos)
    if end == -1:
        raise RespError(f"Missing CRLF at offset {pos}")
    return buf[pos:end], end + 2


def _parse_resp2(buf, pos):
    if pos >= len(buf):
        raise RespError("Unexpected end of stream")
    prefix = buf[pos : pos + 1]
    line, pos = _read_line(buf, pos + 1)
    if prefix == b"+":
        return {"type": "simple_string", "value": line.decode("utf-8")}, pos
    if prefix == b"-":
        text = line.decode("utf-8")
        parts = text.split(" ", 1)
        return {"type": "simple_error", "code": parts[0], "message": parts[1] if len(parts) == 2 else "", "raw": text}, pos
    if prefix == b":":
        return {"type": "integer", "value": int(line)}, pos
    if prefix == b"$":
        length = int(line)
        if length == -1:
            return {"type": "null"}, pos
        end = pos + length
        if end + 2 > len(buf) or buf[end : end + 2] != b"\r\n":
            raise RespError("Truncated bulk string")
        return {"type": "bulk_string", "value": buf[pos:end].decode("utf-8")}, end + 2
    if prefix == b"*":
        count = int(line)
        if count == -1:
            return {"type": "null"}, pos
        items = []
        for _ in range(count):
            item, pos = _parse_resp2(buf, pos)
            items.append(item)
        return {"type": "array", "items": items}, pos
    raise RespError(f"Unsupported RESP prefix: {prefix!r}")


def parse_stream(data):
    buf = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    frames, replies = [], []
    pos = 0
    while pos < len(buf):
        frame, pos = _parse_resp2(buf, pos)
        frames.append(frame)
        replies.append(frame)
    return {
        "valid": True,
        "error": None,
        "frame_count": len(frames),
        "frames": frames,
        "replies": replies,
        "pushes": [],
        "inline_commands": [],
    }


def evaluate_case(case):
    name = str(case.get("name") or "unnamed")
    try:
        if "raw_b64" in case:
            wire = base64.b64decode(case["raw_b64"], validate=True)
        elif "raw" in case:
            wire = case["raw"].encode("utf-8")
        else:
            raise RespError("Case must provide 'raw' or 'raw_b64'")
        res = parse_stream(wire)
        return {"name": name, **res}
    except Exception as exc:
        return {
            "name": name, "valid": False, "error": str(exc),
            "frame_count": 0, "frames": [], "replies": [], "pushes": [], "inline_commands": [],
        }
