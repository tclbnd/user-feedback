"""Basic UUID parsing prototype."""
import re

_HYPHEN_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


class UuidError(ValueError):
    """Raised on invalid UUID operation schema."""


def parse_uuid(text):
    if not isinstance(text, str):
        raise UuidError("uuid value must be a string")
    s = text.strip()
    if s.startswith("{") and s.endswith("}"):
        s = s[1:-1]
    if _HYPHEN_RE.match(s):
        raw = bytes.fromhex(s.replace("-", ""))
        return raw, "hyphenated"
    return None, None


def inspect_uuid(text):
    raw, fmt = parse_uuid(text)
    if raw is None:
        return {
            "ok": False, "input_format": None, "canonical": None, "hex": None,
            "special": None, "variant": None, "version": None, "rfc9562_valid": False, "fields": None,
        }
    hx = raw.hex()
    canon = f"{hx[0:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"
    ver = (raw[6] >> 4) & 0x0F
    return {
        "ok": True,
        "input_format": fmt,
        "canonical": canon,
        "hex": hx,
        "special": None,
        "variant": "rfc9562",
        "version": ver,
        "rfc9562_valid": ver in (1, 2, 3, 4, 5),
        "fields": None,
    }


def v1_to_v6(text):
    info = inspect_uuid(text)
    return {
        "ok": False, "reason": "version_mismatch", "source_canonical": info["canonical"],
        "target_canonical": None, "target_hex": None, "roundtrip_ok": False,
    }


def v6_to_v1(text):
    info = inspect_uuid(text)
    return {
        "ok": False, "reason": "version_mismatch", "source_canonical": info["canonical"],
        "target_canonical": None, "target_hex": None, "roundtrip_ok": False,
    }
