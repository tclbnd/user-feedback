"""RFC 5389 / RFC 8489 STUN binary message codec.

Only the Python standard library is used.  The module implements the fixed
STUN header, the non-contiguous Method/Class bit layout, attribute TLV
padding, the common address/text/error attributes, MESSAGE-INTEGRITY
(HMAC-SHA1) and FINGERPRINT (CRC-32) validation, and the matching encoder.
"""
import hashlib
import hmac
import ipaddress
import struct
import zlib

MAGIC_COOKIE = 0x2112A442
FINGERPRINT_XOR = 0x5354554E

ATTR_MAPPED_ADDRESS = 0x0001
ATTR_USERNAME = 0x0006
ATTR_MESSAGE_INTEGRITY = 0x0008
ATTR_ERROR_CODE = 0x0009
ATTR_XOR_MAPPED_ADDRESS = 0x0020
ATTR_SOFTWARE = 0x8022
ATTR_FINGERPRINT = 0x8028

# Attributes understood by this implementation.  Other types below 0x8000 are
# "comprehension required" (RFC 5389 section 15) and reported to the caller.

_CLASS_TO_BITS = {
    "request": 0x00,
    "indication": 0x01,
    "success_response": 0x02,
    "error_response": 0x03,
}
_BITS_TO_CLASS = {bits: name for name, bits in _CLASS_TO_BITS.items()}

_METHOD_MASK = 0x0FFF


def _derr(code):
    return {
        "op": "decode", "ok": False, "error_code": code, "method": None,
        "msg_class": None, "transaction_id": None, "attributes": [],
        "integrity_valid": None, "fingerprint_valid": None,
        "unknown_comprehension_required": [],
    }


def _eerr(code):
    return {"op": "encode", "ok": False, "error_code": code, "hex": None}


def _unknown_name(atype):
    return "0x%04x" % atype


def _pad4(value):
    return value + b"\x00" * ((-len(value)) & 3)


def _attr(atype, value):
    return struct.pack(">HH", atype, len(value)) + _pad4(value)


def _as_bytes(value):
    """Accept bytes/bytearray directly and strings as hexadecimal."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Header Method/Class bit layout (RFC 5389 section 6)
#
#  0                 1
#  2  3  4 5 6 7 8 9 0 1 2 3 4 5
# +--+--+-+-+-+-+-+-+-+-+-+-+-+-+
# |M |M |M|M|M|C|M|M|M|C|M|M|M|M|
# |11|10|9|8|7|1|6|5|4|0|3|2|1|0|
# +--+--+-+-+-+-+-+-+-+-+-+-+-+-+
#    |         |            |
#    |         |            +- Method bits 3..0
#    |         +-------------- Method bits 6..4
#    +------------------------ Method bits 11..7


def _split_message_type(mtype):
    """Return (method, class_bits) for the 16-bit Message Type field."""
    method = (mtype & 0x000F) | ((mtype & 0x00E0) >> 1) | ((mtype & 0x3E00) >> 2)
    class_bits = ((mtype & 0x0010) >> 4) | ((mtype & 0x0100) >> 7)
    return method, class_bits


def _pack_message_type(method, class_bits):
    mtype = (method & 0x000F) | ((method & 0x0070) << 1) | ((method & 0x0F80) << 2)
    mtype |= (class_bits & 0x01) << 4
    mtype |= (class_bits & 0x02) << 7
    return mtype


# ---------------------------------------------------------------------------
# Address attributes


def _family_name(family_byte):
    if family_byte == 0x01:
        return "ipv4"
    if family_byte == 0x02:
        return "ipv6"
    return None


def _decode_address_value(value, xor, cookie, txid):
    """Parse a MAPPED-ADDRESS / XOR-MAPPED-ADDRESS value into a dict."""
    if len(value) < 4 or value[0] != 0x00:
        return None
    family = _family_name(value[1])
    if family is None:
        return None
    port = struct.unpack(">H", value[2:4])[0]
    if family == "ipv4":
        if len(value) != 8:
            return None
        addr = value[4:8]
        if xor:
            addr = bytes(a ^ b for a, b in zip(addr, cookie))
            port ^= (MAGIC_COOKIE >> 16) & 0xFFFF
        return family, str(ipaddress.IPv4Address(addr)), port
    if len(value) != 20:
        return None
    addr = value[4:20]
    if xor:
        key = cookie + txid
        addr = bytes(a ^ b for a, b in zip(addr, key))
        port ^= (MAGIC_COOKIE >> 16) & 0xFFFF
    return family, str(ipaddress.IPv6Address(addr)), port


def _encode_address_value(family, ip, port, xor, cookie, txid):
    if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 0xFFFF):
        return None
    try:
        addr_obj = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if family == "ipv4":
        if addr_obj.version != 4:
            return None
        addr = addr_obj.packed
        wire_port = port
        if xor:
            wire_port ^= (MAGIC_COOKIE >> 16) & 0xFFFF
            addr = bytes(a ^ b for a, b in zip(addr, cookie))
        return b"\x00\x01" + struct.pack(">H", wire_port) + addr
    if family == "ipv6":
        if addr_obj.version != 6:
            return None
        addr = addr_obj.packed
        wire_port = port
        if xor:
            wire_port ^= (MAGIC_COOKIE >> 16) & 0xFFFF
            addr = bytes(a ^ b for a, b in zip(addr, cookie + txid))
        return b"\x00\x02" + struct.pack(">H", wire_port) + addr
    return None


def _decode_error_code(value):
    if len(value) < 4:
        return None
    if value[0] != 0 or value[1] != 0 or (value[2] & 0xF8) != 0:
        return None
    code = (value[2] & 0x07) * 100 + value[3]
    reason = value[4:].decode("utf-8", errors="replace")
    return {"code": code, "reason": reason}


# ---------------------------------------------------------------------------
# MESSAGE-INTEGRITY / FINGERPRINT


def _hmac_input(raw, mi_offset, mi_len):
    """Bytes HMAC-SHA1 covers for MESSAGE-INTEGRITY.

    Everything before the MESSAGE-INTEGRITY attribute is hashed, with the
    header length adjusted to point just past the MESSAGE-INTEGRITY attribute
    (RFC 5389 section 15.4), regardless of any following FINGERPRINT.
    """
    covered_len = mi_offset + 4 + mi_len - 20
    patched = bytearray(raw[:mi_offset])
    patched[2:4] = struct.pack(">H", covered_len)
    return bytes(patched)


def _fingerprint_input(raw, fp_offset):
    """CRC-32 covers everything before FINGERPRINT, including its header."""
    return raw[:fp_offset]


def _crc32_fingerprint(data):
    return ((zlib.crc32(data) & 0xFFFFFFFF) ^ FINGERPRINT_XOR) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Decoding


def decode_message(hex_str, key=None):
    try:
        raw = bytes.fromhex(hex_str)
    except (TypeError, ValueError):
        return _derr("INVALID_HEX")
    if len(raw) < 20:
        return _derr("TRUNCATED")

    mtype, mlen, cookie = struct.unpack(">HHI", raw[:8])
    txid = raw[8:20]

    if mtype & 0xC000:
        return _derr("INVALID_TOP_BITS")
    if cookie != MAGIC_COOKIE:
        return _derr("INVALID_COOKIE")
    if mlen & 0x03:
        return _derr("UNALIGNED_LENGTH")

    body_len = len(raw) - 20
    if body_len < mlen:
        return _derr("TRUNCATED")
    if body_len > mlen:
        return _derr("TRAILING_BYTES")

    method, class_bits = _split_message_type(mtype)
    msg_class = _BITS_TO_CLASS[class_bits]

    attributes = []
    unknown = []
    integrity_valid = None
    fingerprint_valid = None
    integrity_attr = None
    fingerprint_offset = None
    fingerprint_value = None

    off = 20
    end = 20 + mlen
    while off < end:
        if off + 4 > end:
            return _derr("INVALID_ATTRIBUTE")
        atype, alen = struct.unpack(">HH", raw[off:off + 4])
        value_offset = off + 4
        value_end = value_offset + alen
        next_off = value_offset + ((alen + 3) & ~3)
        if value_end > end or next_off > end:
            return _derr("INVALID_ATTRIBUTE")
        value = raw[value_offset:value_end]

        if atype == ATTR_MAPPED_ADDRESS:
            parsed = _decode_address_value(value, False, raw[4:8], txid)
            if parsed is None:
                return _derr("INVALID_ATTRIBUTE")
            attributes.append({
                "type": "MAPPED-ADDRESS", "family": parsed[0],
                "ip": parsed[1], "port": parsed[2],
            })
        elif atype == ATTR_XOR_MAPPED_ADDRESS:
            parsed = _decode_address_value(value, True, raw[4:8], txid)
            if parsed is None:
                return _derr("INVALID_ATTRIBUTE")
            attributes.append({
                "type": "XOR-MAPPED-ADDRESS", "family": parsed[0],
                "ip": parsed[1], "port": parsed[2],
            })
        elif atype == ATTR_USERNAME:
            attributes.append({
                "type": "USERNAME",
                "value": value.decode("utf-8", errors="replace"),
            })
        elif atype == ATTR_SOFTWARE:
            attributes.append({
                "type": "SOFTWARE",
                "value": value.decode("utf-8", errors="replace"),
            })
        elif atype == ATTR_ERROR_CODE:
            parsed = _decode_error_code(value)
            if parsed is None:
                return _derr("INVALID_ATTRIBUTE")
            attributes.append({
                "type": "ERROR-CODE",
                "code": parsed["code"], "reason": parsed["reason"],
            })
        elif atype == ATTR_MESSAGE_INTEGRITY:
            if alen != 20 or integrity_attr is not None:
                return _derr("INVALID_ATTRIBUTE")
            integrity_attr = (off, alen)
            attributes.append({
                "type": "MESSAGE-INTEGRITY", "value": value.hex(),
            })
        elif atype == ATTR_FINGERPRINT:
            if alen != 4:
                return _derr("INVALID_ATTRIBUTE")
            if next_off != end or fingerprint_offset is not None:
                return _derr("MISPLACED_FINGERPRINT")
            fingerprint_offset = off
            fingerprint_value = value
            attributes.append({
                "type": "FINGERPRINT", "value": value.hex(),
            })
        else:
            if atype < 0x8000:
                unknown.append(_unknown_name(atype))

        off = next_off

    if integrity_attr is not None and key is not None:
        mi_offset, mi_len = integrity_attr
        digest = hmac.new(
            key.encode("utf-8"), _hmac_input(raw, mi_offset, mi_len), hashlib.sha1
        ).digest()
        integrity_valid = hmac.compare_digest(digest, raw[mi_offset + 4:mi_offset + 4 + mi_len])

    if fingerprint_value is not None:
        expected = _crc32_fingerprint(_fingerprint_input(raw, fingerprint_offset))
        actual = struct.unpack(">I", fingerprint_value)[0]
        fingerprint_valid = expected == actual

    return {
        "op": "decode",
        "ok": True,
        "error_code": None,
        "method": method,
        "msg_class": msg_class,
        "transaction_id": txid.hex(),
        "attributes": attributes,
        "integrity_valid": integrity_valid,
        "fingerprint_valid": fingerprint_valid,
        "unknown_comprehension_required": unknown,
    }


# ---------------------------------------------------------------------------
# Encoding


def _encode_attribute(item, cookie, txid):
    if not isinstance(item, dict):
        return None, "INVALID_ATTRIBUTE"
    name = item.get("type")
    if isinstance(name, int) and not isinstance(name, bool):
        raw_value = _as_bytes(item.get("value", ""))
        if raw_value is None:
            return None, "INVALID_ATTRIBUTE"
        return _attr(name, raw_value), None
    if not isinstance(name, str):
        return None, "INVALID_ATTRIBUTE"
    upper = name.strip().upper()

    if upper in ("MAPPED-ADDRESS", "XOR-MAPPED-ADDRESS"):
        family = item.get("family")
        ip = item.get("ip")
        if family is None and isinstance(ip, str):
            try:
                family = "ipv4" if ipaddress.ip_address(ip).version == 4 else "ipv6"
            except ValueError:
                return None, "INVALID_ATTRIBUTE"
        if not isinstance(family, str) or not isinstance(ip, str):
            return None, "INVALID_ATTRIBUTE"
        family = family.lower()
        value = _encode_address_value(
            family, ip, item.get("port"),
            upper == "XOR-MAPPED-ADDRESS", cookie, txid,
        )
        if value is None:
            return None, "INVALID_ATTRIBUTE"
        atype = ATTR_MAPPED_ADDRESS if upper == "MAPPED-ADDRESS" else ATTR_XOR_MAPPED_ADDRESS
        return _attr(atype, value), None

    if upper in ("USERNAME", "SOFTWARE"):
        value = item.get("value")
        if not isinstance(value, str):
            return None, "INVALID_ATTRIBUTE"
        atype = ATTR_USERNAME if upper == "USERNAME" else ATTR_SOFTWARE
        return _attr(atype, value.encode("utf-8")), None

    if upper == "ERROR-CODE":
        code = item.get("code")
        reason = item.get("reason", "")
        if isinstance(code, bool) or not isinstance(code, int) or not (300 <= code <= 699):
            return None, "INVALID_ATTRIBUTE"
        if not isinstance(reason, str):
            return None, "INVALID_ATTRIBUTE"
        value = (
            b"\x00\x00" + bytes([(code // 100) & 0x07, code % 100])
            + reason.encode("utf-8")
        )
        return _attr(ATTR_ERROR_CODE, value), None

    if upper in ("UNKNOWN", "RAW"):
        atype = item.get("attr_type", item.get("type_id", item.get("attribute_type")))
        if isinstance(atype, bool) or not isinstance(atype, int) or not (0 <= atype <= 0xFFFF):
            return None, "INVALID_ATTRIBUTE"
        raw_value = _as_bytes(item.get("value", ""))
        if raw_value is None:
            return None, "INVALID_ATTRIBUTE"
        return _attr(atype, raw_value), None

    # Explicit integrity/fingerprint attributes are generated by key /
    # add_fingerprint instead of being accepted inline.
    return None, "INVALID_ATTRIBUTE"


def encode_message(method, msg_class, transaction_id, attributes, key=None, add_fingerprint=False):
    if isinstance(method, bool) or not isinstance(method, int) or not (0 <= method <= _METHOD_MASK):
        return _eerr("INVALID_ATTRIBUTE")
    if msg_class not in _CLASS_TO_BITS:
        return _eerr("INVALID_ATTRIBUTE")
    if not isinstance(transaction_id, str) or len(transaction_id) != 24:
        return _eerr("INVALID_TXID")
    try:
        txid = bytes.fromhex(transaction_id)
    except ValueError:
        return _eerr("INVALID_TXID")
    if len(txid) != 12:
        return _eerr("INVALID_TXID")
    if not isinstance(attributes, list):
        return _eerr("INVALID_ATTRIBUTE")
    if not isinstance(add_fingerprint, bool):
        return _eerr("INVALID_ATTRIBUTE")
    if key is not None and not isinstance(key, str):
        return _eerr("INVALID_ATTRIBUTE")

    cookie = struct.pack(">I", MAGIC_COOKIE)
    body = bytearray()
    for item in attributes:
        chunk, err = _encode_attribute(item, cookie, txid)
        if err is not None:
            return _eerr(err)
        body += chunk

    mtype = _pack_message_type(method, _CLASS_TO_BITS[msg_class])

    # MESSAGE-INTEGRITY hashes the header + attributes preceding it, with a
    # header length ending at the MESSAGE-INTEGRITY attribute itself.
    if key is not None:
        mi_end_len = len(body) + 24
        prefix = struct.pack(">HHI", mtype, mi_end_len, MAGIC_COOKIE) + txid + bytes(body)
        digest = hmac.new(key.encode("utf-8"), prefix, hashlib.sha1).digest()
        body += struct.pack(">HH", ATTR_MESSAGE_INTEGRITY, 20) + digest

    if add_fingerprint:
        final_len = len(body) + 8
        prefix = struct.pack(">HHI", mtype, final_len, MAGIC_COOKIE) + txid + bytes(body)
        body += struct.pack(">HHI", ATTR_FINGERPRINT, 4, _crc32_fingerprint(prefix))

    header = struct.pack(">HHI", mtype, len(body), MAGIC_COOKIE) + txid
    return {
        "op": "encode", "ok": True, "error_code": None,
        "hex": (header + bytes(body)).hex(),
    }


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "decode":
            out.append(decode_message(item["hex"], key=item.get("key")))
        elif item["op"] == "encode":
            out.append(encode_message(
                item["method"], item["msg_class"], item["transaction_id"],
                item["attributes"], key=item.get("key"),
                add_fingerprint=item.get("add_fingerprint", False),
            ))
    return out
