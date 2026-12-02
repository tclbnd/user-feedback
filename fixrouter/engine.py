"""FIX 4.4 TagValue parser and session processor."""
import base64


class FixError(ValueError):
    """Raised when a FIX 4.4 frame cannot be parsed."""


def parse_message(raw: bytes) -> dict:
    if not raw:
        raise FixError("empty message")
    text = raw.decode("ascii", errors="replace")
    fields = {}
    for token in text.split("\x01"):
        if not token:
            continue
        if "=" not in token:
            raise FixError(f"malformed pair: {token!r}")
        k, v = token.split("=", 1)
        fields[k] = v
    if "8" not in fields or "35" not in fields or "34" not in fields:
        raise FixError("missing basic header tags")
    return {"fields": fields, "groups": {}, "msg_type": fields["35"], "seq_num": int(fields["34"])}


def inspect_session(spec: dict, fallback_name: str = "session") -> dict:
    name = spec.get("name") or fallback_name
    expected_seq = int(spec.get("initial_expected_seq", 1))
    msgs = spec.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise FixError("session must contain non-empty messages list")
    results = []
    for i, item in enumerate(msgs):
        mid = item.get("id") or f"m{i + 1}"
        try:
            raw = bytes.fromhex(item["raw_hex"]) if "raw_hex" in item else base64.b64decode(item["raw_b64"])
            parsed = parse_message(raw)
        except Exception as exc:
            results.append({
                "id": mid,
                "valid": False,
                "action": "reject",
                "msg_type": None,
                "seq_num": None,
                "resend_range": None,
                "fields": {},
                "groups": {},
                "error": str(exc),
            })
            continue
        expected_seq += 1
        results.append({
            "id": mid,
            "valid": True,
            "action": "accept",
            "msg_type": parsed["msg_type"],
            "seq_num": parsed["seq_num"],
            "resend_range": None,
            "fields": parsed["fields"],
            "groups": {},
            "error": None,
        })
    return {
        "name": name,
        "valid": bool(results) and all(r["valid"] for r in results),
        "final_expected_seq": expected_seq,
        "disconnected": False,
        "results": results,
    }
