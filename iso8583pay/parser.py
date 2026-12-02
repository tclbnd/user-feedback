"""Basic ISO 8583 primary-bitmap ASCII field parser."""

ASCII_SPECS = {
    37: 12,
    38: 6,
    39: 2,
    41: 8,
    42: 15,
    49: 3,
}


class Iso8583Error(ValueError):
    """Raised when message decoding fails."""


def parse_message(payload):
    name = str(payload.get("name", "unnamed"))
    try:
        raw = bytes.fromhex("".join(str(payload.get("hex", "")).split()))
        if len(raw) < 10:
            raise Iso8583Error("message too short")
        mti = raw[0:2].hex()
        bm = raw[2:10]
        if bm[0] & 0x80:
            raise Iso8583Error("secondary bitmap unavailable")
        bitmap_fields = []
        for byte_idx, byte in enumerate(bm):
            for bit_idx in range(8):
                if byte & (0x80 >> bit_idx):
                    bitmap_fields.append(1 + byte_idx * 8 + bit_idx)
        pos = 10
        fields = {}
        for de in bitmap_fields:
            size = ASCII_SPECS.get(de)
            if size is None:
                raise Iso8583Error(f"unsupported field DE{de}")
            if pos + size > len(raw):
                raise Iso8583Error(f"DE{de} truncated")
            fields[str(de)] = raw[pos : pos + size].decode("ascii", errors="replace")
            pos += size
        return {
            "name": name,
            "valid": True,
            "error": None,
            "mti": mti,
            "has_secondary_bitmap": False,
            "bitmap_fields": bitmap_fields,
            "fields": fields,
            "tlv": {},
            "mac_verified": None,
            "risk": {"amount_minor": None, "pan_luhn_ok": None},
        }
    except (Iso8583Error, ValueError) as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "mti": None,
            "has_secondary_bitmap": False,
            "bitmap_fields": [],
            "fields": {},
            "tlv": {},
            "mac_verified": None,
            "risk": None,
        }
