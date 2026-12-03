"""Basic multi-base codec prototype."""
import base64

ENCODINGS = ("base16", "base32", "base32hex", "base64", "base64url")


class PemCodecError(ValueError):
    """Raised when an input case violates schema expectations."""


def encode_bytes(encoding, data_hex, padding=True, lowercase=False):
    if encoding not in ENCODINGS or not isinstance(data_hex, str):
        raise PemCodecError("invalid encoding or data_hex")
    try:
        raw = bytes.fromhex(data_hex)
    except ValueError as exc:
        raise PemCodecError(f"invalid hex: {exc}") from exc
    if encoding == "base16":
        out = raw.hex().lower() if lowercase else raw.hex().upper()
    elif encoding == "base32":
        out = base64.b32encode(raw).decode("ascii")
    elif encoding == "base32hex":
        out = base64.b32encode(raw).decode("ascii")
    elif encoding == "base64url":
        out = base64.urlsafe_b64encode(raw).decode("ascii")
    else:
        out = base64.b64encode(raw).decode("ascii")
    if not padding and encoding != "base16":
        out = out.rstrip("=")
    return {"ok": True, "encoding": encoding, "encoded": out, "byte_length": len(raw)}


def decode_bytes(encoding, text, padding_mode="required", case_insensitive=False, strict_canonical=True):
    if encoding not in ENCODINGS or not isinstance(text, str):
        raise PemCodecError("invalid encoding or text")
    try:
        if encoding == "base16":
            raw = base64.b16decode(text, casefold=True)
        elif encoding in ("base32", "base32hex"):
            raw = base64.b32decode(text, casefold=True)
        elif encoding == "base64url":
            raw = base64.urlsafe_b64decode(text)
        else:
            raw = base64.b64decode(text)
    except Exception:
        return {"ok": False, "encoding": encoding, "data_hex": None, "byte_length": None, "error_code": "INVALID_CHAR"}
    return {"ok": True, "encoding": encoding, "data_hex": raw.hex(), "byte_length": len(raw), "error_code": None}
