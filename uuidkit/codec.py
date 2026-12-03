"""Strict RFC 9562 UUID parsing, big-endian layout decoding and conversion."""
import re
from datetime import datetime, timedelta, timezone

#: Ticks (100 ns units) between the Gregorian epoch 1582-10-15 and the
#: Unix epoch 1970-01-01.
GREGORIAN_OFFSET_100NS = 122_192_928_000_000_000

_TICKS_PER_SECOND = 10_000_000  # 100 ns ticks per second
_TICKS_PER_MS = 10_000          # 100 ns ticks per millisecond

_HEX = r"[0-9A-Fa-f]"
_HYPHENATED_BODY = (
    rf"{_HEX}{{8}}-{_HEX}{{4}}-{_HEX}{{4}}-{_HEX}{{4}}-{_HEX}{{12}}"
)
_HYPHEN_RE = re.compile(rf"{_HYPHENATED_BODY}\Z")
_COMPACT_RE = re.compile(rf"{_HEX}{{32}}\Z")
_URN_RE = re.compile(rf"urn:uuid:({_HYPHENATED_BODY})\Z", re.IGNORECASE)

#: Version nibbles accepted as RFC 9562 version fields.
RFC9562_VERSIONS = frozenset({1, 3, 4, 5, 6, 7, 8})


class UuidError(ValueError):
    """Raised on invalid UUID input or operation schema."""


def canonical_hex(raw):
    """Return the lowercase hyphenated canonical form of 16 raw bytes."""
    hx = bytes(raw).hex()
    return f"{hx[0:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"


def parse_uuid(text):
    """Parse a strict UUID text.

    Returns a ``(raw_bytes, input_format)`` tuple where ``input_format`` is
    one of ``"hyphenated"``, ``"compact"`` or ``"urn"``.  A non-string
    ``text`` raises :class:`UuidError`; a string that matches none of the
    strict forms returns ``(None, None)`` so callers can report rejection
    per result.  Input is never whitespace-stripped and braces are rejected.
    """
    if not isinstance(text, str):
        raise UuidError("uuid value must be a string")
    match = _URN_RE.match(text)
    if match is not None:
        return bytes.fromhex(match.group(1).replace("-", "")), "urn"
    if _HYPHEN_RE.match(text):
        return bytes.fromhex(text.replace("-", "")), "hyphenated"
    if _COMPACT_RE.match(text):
        return bytes.fromhex(text), "compact"
    return None, None


def classify_variant(raw):
    """Classify the variant of a non-special 16-byte big-endian UUID."""
    b8 = raw[8]
    if (b8 & 0x80) == 0x00:
        return "ncs"
    if (b8 & 0xC0) == 0x80:
        return "rfc9562"
    if (b8 & 0xE0) == 0xC0:
        return "microsoft"
    return "future"


def _gregorian_utc_iso(timestamp_100ns):
    """Format a 60-bit Gregorian 100 ns timestamp with 7 fractional digits."""
    unix_ticks = timestamp_100ns - GREGORIAN_OFFSET_100NS
    seconds, frac_ticks = divmod(unix_ticks, _TICKS_PER_SECOND)
    moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{frac_ticks:07d}Z"


def _unix_ms_utc_iso(unix_ts_ms):
    """Format a 48-bit Unix millisecond timestamp with 3 fractional digits."""
    seconds, millis = divmod(unix_ts_ms, 1000)
    moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{millis:03d}Z"


def _clock_seq_and_node(raw):
    clock_seq = ((raw[8] & 0x3F) << 8) | raw[9]
    return clock_seq, raw[10:16].hex()


def _v1_fields(raw):
    time_low = int.from_bytes(raw[0:4], "big")
    time_mid = int.from_bytes(raw[4:6], "big")
    time_hi = ((raw[6] & 0x0F) << 8) | raw[7]
    timestamp_100ns = (time_hi << 48) | (time_mid << 32) | time_low
    unix_ms = (timestamp_100ns - GREGORIAN_OFFSET_100NS) // _TICKS_PER_MS
    clock_seq, node = _clock_seq_and_node(raw)
    return {
        "time_low": time_low,
        "time_mid": time_mid,
        "time_hi": time_hi,
        "timestamp_100ns": timestamp_100ns,
        "unix_ms": unix_ms,
        "utc_iso": _gregorian_utc_iso(timestamp_100ns),
        "clock_seq": clock_seq,
        "node": node,
    }


def _v6_fields(raw):
    time_high = int.from_bytes(raw[0:4], "big")
    time_mid = int.from_bytes(raw[4:6], "big")
    time_low = ((raw[6] & 0x0F) << 8) | raw[7]
    timestamp_100ns = (time_high << 28) | (time_mid << 12) | time_low
    unix_ms = (timestamp_100ns - GREGORIAN_OFFSET_100NS) // _TICKS_PER_MS
    clock_seq, node = _clock_seq_and_node(raw)
    return {
        "time_high": time_high,
        "time_mid": time_mid,
        "time_low": time_low,
        "timestamp_100ns": timestamp_100ns,
        "unix_ms": unix_ms,
        "utc_iso": _gregorian_utc_iso(timestamp_100ns),
        "clock_seq": clock_seq,
        "node": node,
    }


def _v7_fields(raw):
    unix_ts_ms = int.from_bytes(raw[0:6], "big")
    rand_a = ((raw[6] & 0x0F) << 8) | raw[7]
    rand_b = int.from_bytes(raw[8:16], "big") & ((1 << 62) - 1)
    return {
        "unix_ts_ms": unix_ts_ms,
        "utc_iso": _unix_ms_utc_iso(unix_ts_ms),
        "rand_a": rand_a,
        "rand_b_hex": f"{rand_b:016x}",
    }


def inspect_uuid(text):
    """Validate and decode one UUID value.

    Syntactically invalid input yields ``ok: False`` with all decoded fields
    set to ``None``; the surrounding case report stays valid so a fixture
    may mix accepted and rejected values.
    """
    raw, input_format = parse_uuid(text)
    if raw is None:
        return {
            "ok": False,
            "input_format": None,
            "canonical": None,
            "hex": None,
            "special": None,
            "variant": None,
            "version": None,
            "rfc9562_valid": False,
            "fields": None,
        }

    hx = raw.hex()
    canon = canonical_hex(raw)

    if raw == b"\x00" * 16:
        return {
            "ok": True,
            "input_format": input_format,
            "canonical": canon,
            "hex": hx,
            "special": "nil",
            "variant": "nil",
            "version": 0,
            "rfc9562_valid": True,
            "fields": None,
        }

    if raw == b"\xff" * 16:
        return {
            "ok": True,
            "input_format": input_format,
            "canonical": canon,
            "hex": hx,
            "special": "max",
            "variant": "max",
            "version": 15,
            "rfc9562_valid": True,
            "fields": None,
        }

    variant = classify_variant(raw)
    version = (raw[6] >> 4) & 0x0F

    if variant != "rfc9562":
        # Non-RFC-9562 variants carry no interpretable version field.
        return {
            "ok": True,
            "input_format": input_format,
            "canonical": canon,
            "hex": hx,
            "special": None,
            "variant": variant,
            "version": None,
            "rfc9562_valid": False,
            "fields": None,
        }

    rfc_valid = version in RFC9562_VERSIONS
    fields = None
    if rfc_valid and version == 1:
        fields = _v1_fields(raw)
    elif rfc_valid and version == 6:
        fields = _v6_fields(raw)
    elif rfc_valid and version == 7:
        fields = _v7_fields(raw)

    return {
        "ok": True,
        "input_format": input_format,
        "canonical": canon,
        "hex": hx,
        "special": None,
        "variant": "rfc9562",
        "version": version,
        "rfc9562_valid": rfc_valid,
        "fields": fields,
    }


def reorder_timestamp_bytes(raw, src_version, dst_version):
    """Reorder the 60-bit Gregorian timestamp between v1 and v6 layouts.

    Variant bits, ``clock_seq`` and ``node`` (bytes 8..15) are preserved;
    only the version nibble in byte 6 and the timestamp packing change.
    The transform is its own inverse, hence lossless.
    """
    raw = bytes(raw)
    if src_version == 1:
        time_low = int.from_bytes(raw[0:4], "big")
        time_mid = int.from_bytes(raw[4:6], "big")
        time_hi = ((raw[6] & 0x0F) << 8) | raw[7]
        timestamp = (time_hi << 48) | (time_mid << 32) | time_low
    elif src_version == 6:
        time_high = int.from_bytes(raw[0:4], "big")
        time_mid = int.from_bytes(raw[4:6], "big")
        time_low = ((raw[6] & 0x0F) << 8) | raw[7]
        timestamp = (time_high << 28) | (time_mid << 12) | time_low
    else:
        raise UuidError(f"cannot convert from version {src_version}")

    out = bytearray(16)
    out[8:16] = raw[8:16]

    if dst_version == 6:
        time_high = (timestamp >> 28) & 0xFFFFFFFF
        time_mid = (timestamp >> 12) & 0xFFFF
        time_low = timestamp & 0x0FFF
        out[0:4] = time_high.to_bytes(4, "big")
        out[4:6] = time_mid.to_bytes(2, "big")
        out[6] = (6 << 4) | (time_low >> 8)
        out[7] = time_low & 0xFF
    elif dst_version == 1:
        time_low = timestamp & 0xFFFFFFFF
        time_mid = (timestamp >> 32) & 0xFFFF
        time_hi = (timestamp >> 48) & 0x0FFF
        out[0:4] = time_low.to_bytes(4, "big")
        out[4:6] = time_mid.to_bytes(2, "big")
        out[6] = (1 << 4) | (time_hi >> 8)
        out[7] = time_hi & 0xFF
    else:
        raise UuidError(f"cannot convert to version {dst_version}")

    return bytes(out)


def _convert(text, src_version, dst_version):
    failure = {
        "ok": False,
        "reason": None,
        "source_canonical": None,
        "target_canonical": None,
        "target_hex": None,
        "roundtrip_ok": False,
    }
    raw, _fmt = parse_uuid(text)
    if raw is None:
        failure["reason"] = "invalid_syntax"
        return failure

    info = inspect_uuid(text)
    failure["source_canonical"] = info["canonical"]

    if (
        info["special"] is not None
        or info["variant"] != "rfc9562"
        or info["version"] != src_version
    ):
        failure["reason"] = "version_mismatch"
        return failure

    target_raw = reorder_timestamp_bytes(raw, src_version, dst_version)
    target_canon = canonical_hex(target_raw)
    roundtrip_raw = reorder_timestamp_bytes(target_raw, dst_version, src_version)

    return {
        "ok": True,
        "reason": None,
        "source_canonical": info["canonical"],
        "target_canonical": target_canon,
        "target_hex": target_raw.hex(),
        "roundtrip_ok": roundtrip_raw == raw,
    }


def v1_to_v6(text):
    """Convert a valid RFC 9562 v1 UUID to the equivalent v6 layout."""
    return _convert(text, 1, 6)


def v6_to_v1(text):
    """Convert a valid RFC 9562 v6 UUID back to the equivalent v1 layout."""
    return _convert(text, 6, 1)
