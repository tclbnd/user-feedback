"""ISO 8583:1987 binary financial message unpacker and risk validator.

Supports a 4-digit compressed-BCD MTI, primary/secondary bitmaps, fixed and
odd-length BCD fields (left/right zero padding), LLVAR/LLLVAR fields
(PAN with Luhn check, Track 2, BER-TLV DE48/DE55) and DE64/DE128 MAC
verification.  Malformed BCD, out-of-range lengths and trailing bytes are
rejected with :class:`Iso8583Error`.
"""

import hashlib
import hmac
from datetime import datetime


class Iso8583Error(ValueError):
    """Raised when message decoding fails."""


# Fixed-length fields: de -> (logical length, encoding).
# Logical length is BCD digits for BCD fields and bytes for ASCII/BIN.
_FIXED = {
    3: (6, "bcd_r"),
    4: (12, "bcd_r"),
    7: (10, "bcd_r"),
    11: (6, "bcd_r"),
    12: (6, "bcd_r"),
    13: (4, "bcd_r"),
    22: (3, "bcd_r"),
    25: (2, "bcd_r"),
    37: (12, "ascii"),
    38: (6, "ascii"),
    39: (2, "ascii"),
    41: (8, "ascii"),
    42: (15, "ascii"),
    49: (3, "ascii"),
    64: (8, "bin"),
    70: (3, "bcd_r"),
    90: (42, "ascii"),
    128: (8, "bin"),
}

# Variable-length fields: de -> (prefix kind, encoding, max logical length).
_VAR = {
    2: ("LL", "bcd_l", 19),
    32: ("LL", "bcd_l", 11),
    35: ("LL", "track2", 37),
    48: ("LLL", "tlv", 999),
    55: ("LLL", "tlv", 999),
    102: ("LL", "ascii", 28),
}


# --------------------------------------------------------------------------
# Low level decoders
# --------------------------------------------------------------------------
def _nibbles(data):
    """Yield (high, low) nibble pairs for every byte."""
    for byte in data:
        yield byte >> 4, byte & 0x0F


def _decode_bcd_right(data, digits):
    """Compressed BCD, right aligned: an odd length is left padded with 0."""
    out = []
    if digits % 2 == 1:
        high, low = data[0] >> 4, data[0] & 0x0F
        if high != 0:
            raise Iso8583Error("BCD right padding nibble must be 0")
        if low > 9:
            raise Iso8583Error("illegal BCD digit")
        out.append(str(low))
        data = data[1:]
    for high, low in _nibbles(data):
        if high > 9 or low > 9:
            raise Iso8583Error("illegal BCD digit")
        out.append(str(high))
        out.append(str(low))
    text = "".join(out)
    if len(text) != digits:
        raise Iso8583Error("BCD length mismatch")
    return text


def _decode_bcd_left(data, digits):
    """Compressed BCD, left aligned: an odd length is right padded with 0."""
    out = []
    for high, low in _nibbles(data):
        if high > 9 or low > 9:
            raise Iso8583Error("illegal BCD digit")
        out.append(str(high))
        out.append(str(low))
    text = "".join(out)
    if digits % 2 == 1:
        if not text or text[-1] != "0":
            raise Iso8583Error("BCD left padding nibble must be 0")
        text = text[:-1]
    if len(text) != digits:
        raise Iso8583Error("BCD length mismatch")
    return text


def _decode_track2(data, digits):
    """Track 2: BCD left aligned; nibble 0xD renders as '='."""
    chars = []
    for high, low in _nibbles(data):
        for nibble in (high, low):
            if nibble <= 9:
                chars.append(str(nibble))
            elif nibble == 0xD:
                chars.append("=")
            else:
                raise Iso8583Error("illegal Track 2 nibble")
    text = "".join(chars)
    if digits % 2 == 1:
        if not text or text[-1] != "0":
            raise Iso8583Error("Track 2 padding nibble must be 0")
        text = text[:-1]
    if len(text) != digits:
        raise Iso8583Error("Track 2 length mismatch")
    return text


def _decode_ascii(data, digits):
    for byte in data:
        if byte < 0x20 or byte > 0x7E:
            raise Iso8583Error("illegal ASCII byte")
    text = data.decode("ascii")
    if len(text) != digits:
        raise Iso8583Error("ASCII length mismatch")
    return text


def _read_tlv(buf):
    """Parse EMV / ISO 7816-4 BER-TLV into [[TAG_UPPER, VAL_LOWER], ...]."""
    entries = []
    i = 0
    n = len(buf)
    while i < n:
        tag_start = i
        first = buf[i]
        i += 1
        if (first & 0x1F) == 0x1F:  # multi-byte tag continuation
            while True:
                if i >= n:
                    raise Iso8583Error("truncated TLV tag")
                b = buf[i]
                i += 1
                if not (b & 0x80):
                    break
        tag = buf[tag_start:i].hex().upper()

        if i >= n:
            raise Iso8583Error("truncated TLV length")
        length = buf[i]
        i += 1
        if length & 0x80:  # long-form length
            count = length & 0x7F
            if count == 0 or count > 4:
                raise Iso8583Error("unsupported TLV length form")
            if i + count > n:
                raise Iso8583Error("truncated TLV length bytes")
            length = int.from_bytes(buf[i:i + count], "big")
            i += count
        if i + length > n:
            raise Iso8583Error("truncated TLV value")
        entries.append([tag, buf[i:i + length].hex()])
        i += length
    return entries


def _bitmap_fields(bitmap, base):
    fields = []
    for byte_idx, byte in enumerate(bitmap):
        for bit_idx in range(8):
            if byte & (0x80 >> bit_idx):
                fields.append(base + byte_idx * 8 + bit_idx)
    return fields


def _luhn_ok(pan):
    total = 0
    for idx, ch in enumerate(reversed(pan)):
        digit = ord(ch) - ord("0")
        if idx % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _take(raw, pos, size, what):
    if pos + size > len(raw):
        raise Iso8583Error(f"{what} truncated")
    return raw[pos:pos + size], pos + size


def _decode_field(enc, data, logical_len):
    if enc == "bcd_r":
        return _decode_bcd_right(data, logical_len)
    if enc == "bcd_l":
        return _decode_bcd_left(data, logical_len)
    if enc == "track2":
        return _decode_track2(data, logical_len)
    if enc == "ascii":
        return _decode_ascii(data, logical_len)
    if enc in ("bin", "tlv"):
        return data.hex()
    raise Iso8583Error(f"unknown encoding {enc}")


def _validate_calendar(fields):
    checks = (
        ("7", "%m%d%H%M%S", "DE7 invalid calendar date/time"),
        ("12", "%H%M%S", "DE12 invalid time"),
        ("13", "%m%d", "DE13 invalid date"),
    )
    for de, fmt, message in checks:
        if de in fields:
            try:
                datetime.strptime(fields[de], fmt)
            except ValueError as exc:
                raise Iso8583Error(message) from exc


# --------------------------------------------------------------------------
# Message assembly
# --------------------------------------------------------------------------
def _unpack(raw, key):
    # ---- MTI: 2 compressed-BCD bytes, 4 digits, leading digit must be 0 ----
    mti_bytes, pos = _take(raw, 0, 2, "MTI")
    nibs = [mti_bytes[0] >> 4, mti_bytes[0] & 0x0F,
            mti_bytes[1] >> 4, mti_bytes[1] & 0x0F]
    for nibble in nibs:
        if nibble > 9:
            raise Iso8583Error("illegal BCD in MTI")
    if nibs[0] != 0:
        raise Iso8583Error("MTI must start with 0")
    mti = "".join(str(n) for n in nibs)

    # ---- primary bitmap (+ optional secondary bitmap) ----
    primary, pos = _take(raw, pos, 8, "primary bitmap")
    has_secondary = bool(primary[0] & 0x80)
    present = _bitmap_fields(primary, 1)
    if has_secondary:
        secondary, pos = _take(raw, pos, 8, "secondary bitmap")
        if secondary == b"\x00" * 8:
            raise Iso8583Error("secondary bitmap must not be empty")
        if secondary[0] & 0x80:
            raise Iso8583Error("bit 65 must be 0")
        present += _bitmap_fields(secondary, 65)

    # DE1 is only the secondary-bitmap indicator; it carries no data body.
    data_fields = [de for de in present if de != 1]
    # DE64/DE128 carry the MAC and always close the message body.
    mac_de = 128 if has_secondary else 64
    body_fields = [de for de in data_fields if de not in (64, 128)]
    if any(de in data_fields for de in (64, 128)) and (
        not data_fields or data_fields[-1] != mac_de
        or (64 in data_fields and 128 in data_fields)
    ):
        raise Iso8583Error(f"DE{mac_de} MAC must be the final field")

    fields = {}
    tlv = {}

    for de in body_fields:
        if de in _FIXED:
            logical_len, enc = _FIXED[de]
            if enc in ("bcd_r", "bcd_l", "track2"):
                size = (logical_len + 1) // 2
            else:
                size = logical_len
            data, pos = _take(raw, pos, size, f"DE{de}")
            fields[str(de)] = _decode_field(enc, data, logical_len)
        elif de in _VAR:
            prefix, enc, max_len = _VAR[de]
            if prefix == "LL":
                lb, pos = _take(raw, pos, 1, f"DE{de} LLVAR length")
                hi, lo = lb[0] >> 4, lb[0] & 0x0F
                if hi > 9 or lo > 9:
                    raise Iso8583Error(f"DE{de} illegal BCD length prefix")
                logical_len = hi * 10 + lo
            else:
                lb, pos = _take(raw, pos, 2, f"DE{de} LLLVAR length")
                n0, n1 = lb[0] >> 4, lb[0] & 0x0F
                n2, n3 = lb[1] >> 4, lb[1] & 0x0F
                if n0 != 0 or n1 > 9 or n2 > 9 or n3 > 9:
                    raise Iso8583Error(f"DE{de} illegal BCD length prefix")
                logical_len = n1 * 100 + n2 * 10 + n3
            if logical_len > max_len:
                raise Iso8583Error(
                    f"DE{de} length {logical_len} exceeds max {max_len}"
                )
            if enc in ("bcd_l", "track2"):
                size = (logical_len + 1) // 2
            else:
                size = logical_len  # ASCII/TLV length counts bytes
            data, pos = _take(raw, pos, size, f"DE{de}")
            fields[str(de)] = _decode_field(enc, data, logical_len)
            if enc == "tlv":
                tlv[str(de)] = _read_tlv(data)
        else:
            raise Iso8583Error(f"unsupported field DE{de}")

    # ---- trailing MAC field (DE64/DE128), always the final 8 bytes ----
    mac_verified = None
    if mac_de in data_fields:
        mac_bytes, pos = _take(raw, pos, 8, f"DE{mac_de}")
        fields[str(mac_de)] = mac_bytes.hex()
        if key is not None:
            expected = hmac.new(key, raw[:-8], hashlib.sha256).digest()[:8]
            mac_verified = hmac.compare_digest(expected, mac_bytes)

    if pos != len(raw):
        raise Iso8583Error(
            f"trailing bytes: {len(raw) - pos} unconsumed byte(s)"
        )

    _validate_calendar(fields)

    if key is not None and mac_de not in data_fields:
        raise Iso8583Error(f"mac_key provided but DE{mac_de} absent")

    risk = {
        "amount_minor": int(fields["4"]) if "4" in fields else None,
        "pan_luhn_ok": _luhn_ok(fields["2"]) if "2" in fields else None,
    }

    return {
        "mti": mti,
        "has_secondary_bitmap": has_secondary,
        "bitmap_fields": present,
        "fields": fields,
        "tlv": tlv,
        "mac_verified": mac_verified,
        "risk": risk,
    }


def _decode_key(payload):
    key_text = str(payload.get("mac_key_hex", "") or "").strip()
    if not key_text:
        return None
    try:
        return bytes.fromhex("".join(key_text.split()))
    except ValueError as exc:
        raise Iso8583Error("invalid mac_key_hex") from exc


def parse_message(payload):
    name = str(payload.get("name", "unnamed"))
    failure = {
        "name": name,
        "valid": False,
        "error": None,
        "mti": None,
        "has_secondary_bitmap": False,
        "bitmap_fields": [],
        "fields": {},
        "tlv": {},
        "mac_verified": None,
        "risk": None,
    }
    try:
        try:
            raw = bytes.fromhex("".join(str(payload.get("hex", "")).split()))
        except ValueError as exc:
            raise Iso8583Error("invalid hex input") from exc
        if len(raw) < 10:
            raise Iso8583Error("message too short")
        key = _decode_key(payload)
        result = _unpack(raw, key)
        return {"name": name, "valid": True, "error": None, **result}
    except (Iso8583Error, ValueError) as exc:
        failure["error"] = str(exc) or exc.__class__.__name__
        return failure
