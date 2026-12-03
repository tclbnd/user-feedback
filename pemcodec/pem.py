"""Basic PEM parsing, re-encoding, and case evaluation prototype."""
import base64
from .rfc4648 import PemCodecError, decode_bytes, encode_bytes


def parse_pem(text, strict_canonical=True, max_line_length=64):
    if not isinstance(text, str):
        raise PemCodecError("text must be a string")
    lines = text.splitlines()
    blocks = []
    label, body = None, []
    for line in lines:
        if line.startswith("-----BEGIN ") and line.endswith("-----"):
            label = line[11:-5]
            body = []
        elif line.startswith("-----END ") and line.endswith("-----") and label is not None:
            raw = base64.b64decode("".join(body))
            blocks.append({"label": label, "data_hex": raw.hex(), "byte_length": len(raw), "line_count": len(body)})
            label = None
            break
        elif label is not None:
            body.append(line.strip())
    return {"ok": True, "blocks": blocks, "block_count": len(blocks), "error_code": None}


def reencode_pem(text, strict_canonical=True, max_line_length=64, line_width=64, eol="\n"):
    parsed = parse_pem(text, strict_canonical=strict_canonical, max_line_length=max_line_length)
    parts = []
    for blk in parsed["blocks"]:
        b64 = base64.b64encode(bytes.fromhex(blk["data_hex"])).decode("ascii")
        lines = [f"-----BEGIN {blk['label']}-----"]
        if b64:
            lines.append(b64)
        lines.append(f"-----END {blk['label']}-----")
        parts.append(eol.join(lines) + eol)
    return {"ok": True, "pem": "".join(parts), "block_count": len(parsed["blocks"]), "error_code": None}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise PemCodecError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "encode":
                out = encode_bytes(op.get("encoding"), op.get("data_hex"), padding=op.get("padding", True), lowercase=op.get("lowercase", False))
            elif k == "decode":
                out = decode_bytes(op.get("encoding"), op.get("text"), padding_mode=op.get("padding_mode", "required"),
                                   case_insensitive=op.get("case_insensitive", False), strict_canonical=op.get("strict_canonical", True))
            elif k == "parse_pem":
                out = parse_pem(op.get("text"), strict_canonical=op.get("strict_canonical", True), max_line_length=op.get("max_line_length", 64))
            elif k == "reencode_pem":
                out = reencode_pem(op.get("text"), strict_canonical=op.get("strict_canonical", True),
                                   max_line_length=op.get("max_line_length", 64), line_width=op.get("line_width", 64), eol=op.get("eol", "\n"))
            else:
                raise PemCodecError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except PemCodecError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
