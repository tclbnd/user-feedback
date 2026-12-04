"""Strict OASIS MQTT v3.1.1 / v5.0 control-packet decoder and topic matcher.

Enforces the protocol boundary rules from ``README.md`` and the OASIS MQTT
specifications: fixed-header type/reserved-flag validation, minimal Variable
Byte Integer encoding, strict single-frame framing (no truncation or trailing
bytes), PUBLISH/SUBSCRIBE/UNSUBSCRIBE and Packet Identifier checks, MQTT v5.0
Properties skipping, strict UTF-8 / control-character validation, Topic Filter
wildcard level rules, ``$`` system-topic isolation and correct parent-level
matching for trailing ``#`` filters.  Standard library only.
"""

from __future__ import annotations

PACKET_NAMES = {
    1: "CONNECT", 2: "CONNACK", 3: "PUBLISH", 4: "PUBACK", 5: "PUBREC",
    6: "PUBREL", 7: "PUBCOMP", 8: "SUBSCRIBE", 9: "SUBACK", 10: "UNSUBSCRIBE",
    11: "UNSUBACK", 12: "PINGREQ", 13: "PINGRESP", 14: "DISCONNECT",
}

# Required low-nibble fixed-header flags for packet types whose reserved bits
# are defined by the specification.  PUBLISH (type 3) carries DUP/QoS/RETAIN
# semantics and is validated separately.  PUBREL/SUBSCRIBE/UNSUBSCRIBE must
# use the reserved pattern 0010 (flags == 0x2).
REQUIRED_HEADER_FLAGS = {
    1: 0x0,    # CONNECT
    2: 0x0,    # CONNACK
    4: 0x0,    # PUBACK
    5: 0x0,    # PUBREC
    6: 0x2,    # PUBREL
    7: 0x0,    # PUBCOMP
    8: 0x2,    # SUBSCRIBE
    9: 0x0,    # SUBACK
    10: 0x2,   # UNSUBSCRIBE
    11: 0x0,   # UNSUBACK
    12: 0x0,   # PINGREQ
    13: 0x0,   # PINGRESP
    14: 0x0,   # DISCONNECT
}

# Packet types whose variable header carries a two-byte Packet Identifier.
PACKET_ID_TYPES = {4, 5, 6, 7, 9, 10, 11}

# An MQTT UTF-8 string / Topic length prefix is two bytes wide.
MAX_STRING_BYTES = 65535


def _err(code):
    return {
        "op": "decode_packet", "ok": False, "error_code": code,
        "packet_type": None, "flags": None, "dup": None, "qos": None,
        "retain": None, "packet_id": None, "topic": None, "payload_len": None,
        "subscriptions": [],
    }


def _match_err(code):
    return {"op": "match_topic", "ok": False, "error_code": code, "matched": []}


def _read_vbi(data, pos):
    """Decode an MQTT Variable Byte Integer at ``data[pos]``.

    Returns ``(value, next_pos, minimal)``.  ``value`` is ``None`` when the
    integer is truncated or would need more than four bytes.  ``minimal`` is
    ``False`` when the encoding is not the shortest possible one: in a
    multi-byte encoding the terminating byte's seven payload bits are the most
    significant group and must be non-zero.
    """
    value = 0
    for index in range(4):
        if pos >= len(data):
            return None, pos, False
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << (7 * index)
        if (byte & 0x80) == 0:
            minimal = index == 0 or (byte & 0x7F) != 0
            return value, pos, minimal
    # All four bytes carried the continuation bit: the VBI is malformed
    # (the encoding is limited to four bytes).
    return None, pos, False


def _has_forbidden_control_char(text):
    """Return True for Unicode control characters (C0, DEL and C1).

    MQTT UTF-8 strings forbid U+0000 and the strict control-character rules
    reject the C0/C1 control ranges together with U+007F.
    """
    for ch in text:
        code = ord(ch)
        if code <= 0x1F or 0x7F <= code <= 0x9F:
            return True
    return False


def _decode_mqtt_string(raw):
    """Strictly decode an MQTT UTF-8 string field.

    Returns ``(text, None)`` or ``(None, error_code)`` with ``INVALID_UTF8``
    for malformed UTF-8 (including surrogate encodings) or forbidden control
    characters.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "INVALID_UTF8"
    if _has_forbidden_control_char(text):
        return None, "INVALID_UTF8"
    return text, None


def _read_string_field(body, pos):
    """Read a 2-byte-length-prefixed UTF-8 string from ``body`` at ``pos``.

    Returns ``(text, next_pos, error_code)``; ``text`` is ``None`` on failure
    and ``error_code`` is ``TRUNCATED`` or ``INVALID_UTF8``.
    """
    if pos + 2 > len(body):
        return None, pos, "TRUNCATED"
    length = int.from_bytes(body[pos:pos + 2], "big")
    pos += 2
    if pos + length > len(body):
        return None, pos, "TRUNCATED"
    text, code = _decode_mqtt_string(body[pos:pos + length])
    if text is None:
        return None, pos + length, code
    return text, pos + length, None


def _read_u16(body, pos):
    """Read a big-endian unsigned 16-bit field; returns ``(value, pos, code)``."""
    if pos + 2 > len(body):
        return None, pos, "TRUNCATED"
    return int.from_bytes(body[pos:pos + 2], "big"), pos + 2, None


def _read_u8(body, pos):
    """Read one byte; returns ``(value, pos, code)``."""
    if pos >= len(body):
        return None, pos, "TRUNCATED"
    return body[pos], pos + 1, None


def _skip_v5_properties(body, pos):
    """Skip an MQTT v5.0 Properties section.

    The section is a Variable Byte Integer property length followed by that
    many opaque property bytes.  Returns ``(next_pos, error_code)`` so the
    caller stays aligned for the following fields or payload.
    """
    prop_len, next_pos, minimal = _read_vbi(body, pos)
    if prop_len is None:
        return pos, "TRUNCATED"
    if not minimal:
        return next_pos, "NON_MINIMAL_VBI"
    pos = next_pos
    if pos + prop_len > len(body):
        return pos, "TRUNCATED"
    return pos + prop_len, None


def _valid_subscription_options(options, protocol_version):
    """Validate a SUBSCRIBE Subscription Options byte (MQTT §3.8.3)."""
    qos = options & 0x03
    if qos == 3:
        # QoS level 3 is reserved and must never be used.
        return False
    if protocol_version == 5:
        # Bits 7-6 are reserved and MUST be zero; Retain Handling (bits 5-4)
        # may be 0, 1 or 2, with 3 reserved.  No Local (bit 2) and Retain As
        # Published (bit 3) are defined flags.
        if options & 0xC0:
            return False
        if ((options >> 4) & 0x03) == 3:
            return False
        return True
    # MQTT v3.1.1 defines only the low two QoS bits; bits 7-2 are reserved.
    return (options & 0xFC) == 0


def validate_filter_text(flt):
    """Validate an MQTT Topic Filter string (MQTT §4.7.1 / §4.7.3).

    Returns ``(levels, None)`` with the ``/``-separated levels for a legal
    filter, or ``(None, error_code)`` where the code is ``INVALID_UTF8`` or
    ``INVALID_FILTER``.
    """
    if not isinstance(flt, str) or flt == "":
        return None, "INVALID_FILTER"
    if _has_forbidden_control_char(flt):
        return None, "INVALID_UTF8"
    if len(flt.encode("utf-8")) > MAX_STRING_BYTES:
        return None, "INVALID_FILTER"
    levels = flt.split("/")
    for index, level in enumerate(levels):
        if "#" in level:
            # The multi-level wildcard is legal only as the complete final
            # level, e.g. "a/b/#" or the standalone "#".  "sport/tennis#" and
            # "#/a" are therefore rejected (MQTT-4.7.1.2-1).
            if level != "#" or index != len(levels) - 1:
                return None, "INVALID_FILTER"
        if "+" in level and level != "+":
            # The single-level wildcard must occupy an entire level, so
            # "a+b", "a/+b" and "+a" are illegal (MQTT-4.7.1.3-1).
            return None, "INVALID_FILTER"
    return levels, None


def topic_matches_filter(topic_levels, filter_levels):
    """Match a validated Topic Name against a validated Topic Filter.

    Implements the §4.7.1 wildcard level rules and the §4.7.2 ``$`` system
    topic isolation rule: a filter whose first level is a wildcard (``+`` or
    ``#``) never matches a Topic Name whose first level starts with ``$``
    (MQTT-4.7.2-1).  A trailing ``#`` matches its parent level as well as
    every deeper level, so ``a/b/#`` matches the topic ``a/b``.
    """
    system_namespace = bool(topic_levels) and topic_levels[0].startswith("$")
    ti = 0
    for fi, level in enumerate(filter_levels):
        if level == "#":
            if fi == 0 and system_namespace:
                # Standalone "#" must not penetrate the $ system namespace.
                return False
            # "#" is the final filter level and matches zero or more
            # additional topic levels; returning immediately also covers the
            # parent topic (ti == len(topic_levels)).
            return True
        if fi == 0 and level == "+" and system_namespace:
            # A leading "+" wildcard must not match a "$"-prefixed first level.
            return False
        if ti >= len(topic_levels):
            return False
        if level != "+" and level != topic_levels[ti]:
            return False
        ti += 1
    return ti == len(topic_levels)


def decode_packet(hex_str, protocol_version=4):
    """Decode one complete MQTT control packet from a hex string.

    Returns the output contract dict.  Every protocol violation produces
    ``ok: False`` with one of the documented ``error_code`` values and no
    partial packet fields.
    """
    try:
        raw = bytes.fromhex(hex_str) if isinstance(hex_str, str) else bytes(hex_str)
    except (ValueError, TypeError):
        return _err("INVALID_HEX")

    # A control packet always contains at least the fixed header byte and one
    # Variable Byte Integer byte (the Remaining Length may be zero).
    if len(raw) < 2:
        return _err("TRUNCATED")

    ptype = raw[0] >> 4
    flags = raw[0] & 0x0F
    if ptype not in PACKET_NAMES:
        return _err("INVALID_PACKET_TYPE")

    # --- Remaining Length: strict VBI with shortest-encoding enforcement ----
    rem_len, vbi_end, minimal = _read_vbi(raw, 1)
    if rem_len is None:
        return _err("TRUNCATED")
    if not minimal:
        return _err("NON_MINIMAL_VBI")

    frame_end = vbi_end + rem_len
    if frame_end > len(raw):
        # Declared Remaining Length exceeds the bytes available.
        return _err("TRUNCATED")
    if frame_end < len(raw):
        # One input must contain exactly one frame: any residual bytes are a
        # trailing-bytes protocol violation.
        return _err("TRAILING_BYTES")

    body = raw[vbi_end:frame_end]

    # --- Fixed header flag validation -------------------------------------
    dup = qos = retain = None
    if ptype == 3:
        qos = (flags >> 1) & 0x03
        dup = bool((flags >> 3) & 1)
        retain = bool(flags & 1)
        if qos == 3:
            # QoS level 3 is reserved and MUST NOT be used.
            return _err("INVALID_QOS")
        if dup and qos == 0:
            # MQTT-3.3.1-3: DUP MUST be 0 for a QoS 0 PUBLISH.
            return _err("INVALID_FLAGS")
    elif flags != REQUIRED_HEADER_FLAGS[ptype]:
        # Reserved fixed-header flag bits (e.g. PUBREL/SUBSCRIBE must be 0010).
        return _err("INVALID_FLAGS")

    out = {
        "op": "decode_packet", "ok": True, "error_code": None,
        "packet_type": PACKET_NAMES[ptype], "flags": flags,
        "dup": dup, "qos": qos, "retain": retain,
        "packet_id": None, "topic": None, "payload_len": None,
        "subscriptions": [],
    }

    # --- PUBLISH ------------------------------------------------------------
    if ptype == 3:
        pos = 0
        topic, pos, code = _read_string_field(body, pos)
        if code is not None:
            return _err(code)
        if topic == "":
            return _err("INVALID_TOPIC")
        if "#" in topic or "+" in topic:
            # Wildcards are legal in Topic Filters only, never in Topic Names.
            return _err("INVALID_TOPIC")
        out["topic"] = topic

        if qos > 0:
            packet_id, pos, code = _read_u16(body, pos)
            if code is not None:
                return _err(code)
            if packet_id == 0:
                # Packet Identifiers MUST be non-zero (MQTT-2.3.1-1).
                return _err("INVALID_PACKET_ID")
            out["packet_id"] = packet_id

        if protocol_version == 5:
            # Skip the v5.0 Properties section (length-prefixed opaque blob).
            pos, code = _skip_v5_properties(body, pos)
            if code is not None:
                return _err(code)

        out["payload_len"] = len(body) - pos
        return out

    # --- SUBSCRIBE ----------------------------------------------------------
    if ptype == 8:
        packet_id, pos, code = _read_u16(body, 0)
        if code is not None:
            return _err(code)
        if packet_id == 0:
            return _err("INVALID_PACKET_ID")
        out["packet_id"] = packet_id

        if protocol_version == 5:
            pos, code = _skip_v5_properties(body, pos)
            if code is not None:
                return _err(code)

        subscriptions = []
        while pos < len(body):
            flt, pos, code = _read_string_field(body, pos)
            if code is not None:
                return _err(code)
            _levels, filter_code = validate_filter_text(flt)
            if filter_code is not None:
                return _err(filter_code)

            options, pos, code = _read_u8(body, pos)
            if code is not None:
                return _err(code)
            if not _valid_subscription_options(options, protocol_version):
                return _err("INVALID_SUB_OPTIONS")
            subscriptions.append({"filter": flt, "qos": options & 0x03})

        if not subscriptions:
            return _err("EMPTY_SUBSCRIPTIONS")
        out["subscriptions"] = subscriptions
        return out

    # --- Control acknowledgements and other Packet-ID carriers --------------
    # PUBACK / PUBREC / PUBREL / PUBCOMP / SUBACK / UNSUBACK / UNSUBSCRIBE all
    # begin with a non-zero Packet Identifier; fixed-header flags and framing
    # were validated above.  UNSUBSCRIBE topic filters are governed by the same
    # filter rules exposed through validate_filter / match_topic.
    if ptype in PACKET_ID_TYPES:
        packet_id, _pos, code = _read_u16(body, 0)
        if code is not None:
            return _err(code)
        if packet_id == 0:
            return _err("INVALID_PACKET_ID")
        out["packet_id"] = packet_id
        return out

    # CONNECT / CONNACK / PINGREQ / PINGRESP / DISCONNECT: the fixed header
    # type/flags and the exact single-frame framing have already been validated;
    # none of their variable-header fields are part of the output contract.
    return out


def validate_filter(flt):
    _levels, code = validate_filter_text(flt)
    if code is None:
        return {"op": "validate_filter", "valid": True, "error_code": None}
    return {"op": "validate_filter", "valid": False, "error_code": code}


def match_topic(topic, filters):
    if not isinstance(topic, str) or topic == "":
        return _match_err("INVALID_TOPIC")
    if _has_forbidden_control_char(topic):
        return _match_err("INVALID_UTF8")
    if len(topic.encode("utf-8")) > MAX_STRING_BYTES:
        return _match_err("INVALID_TOPIC")
    if "#" in topic or "+" in topic:
        # Wildcard characters are permitted in Topic Filters only.
        return _match_err("INVALID_TOPIC")

    topic_levels = topic.split("/")
    if not isinstance(filters, list):
        return _match_err("INVALID_FILTER")
    matched = []
    for flt in filters:
        filter_levels, code = validate_filter_text(flt)
        if filter_levels is None:
            return _match_err(code)
        if topic_matches_filter(topic_levels, filter_levels):
            matched.append(flt)
    return {"op": "match_topic", "ok": True, "error_code": None, "matched": matched}


def run_scenario(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "decode_packet":
            out.append(decode_packet(item["hex"], item.get("protocol_version", 4)))
        elif op == "validate_filter":
            out.append(validate_filter(item["filter"]))
        elif op == "match_topic":
            out.append(match_topic(item["topic"], item["filters"]))
    return out
