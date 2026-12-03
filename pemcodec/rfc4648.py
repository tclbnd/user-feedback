"""Strict RFC 4648 multi-base codec.

Implements ``base16`` (RFC 4648 §8), ``base32`` (§6 Table 3),
``base32hex`` (§7 Table 4), ``base64`` (§4 Table 1) and
``base64url`` (§5 Table 2) with:

* strict alphabet isolation (cross-alphabet characters are rejected),
* optional ASCII case folding only where the specification allows it
  (base16 / base32 / base32hex; the base64 families stay case-sensitive),
* strict contiguous-suffix ``=`` padding handling with the RFC remainder
  classes and three padding strategies (``required`` / ``forbidden`` /
  ``optional``),
* RFC 4648 §3.5 non-canonical trailing-bit enforcement.

Payload malformations are returned as ``{"ok": False, "error_code": ...}``
dictionaries; schema/argument violations raise :class:`PemCodecError`.
"""
import re

ENCODINGS = ("base16", "base32", "base32hex", "base64", "base64url")

PADDING_MODES = ("required", "forbidden", "optional")

# Deterministic operation error codes.
ERR_INVALID_CHAR = "INVALID_CHAR"
ERR_ODD_LENGTH = "ODD_LENGTH"
ERR_INVALID_PADDING = "INVALID_PADDING"
ERR_NON_CANONICAL_BITS = "NON_CANONICAL_BITS"

_BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_BASE32HEX_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
_BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_BASE64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

# width: bits per symbol; quantum: output symbols per padding quantum.
_SPECS = {
    "base32": {"alphabet": _BASE32_ALPHABET, "width": 5, "quantum": 8},
    "base32hex": {"alphabet": _BASE32HEX_ALPHABET, "width": 5, "quantum": 8},
    "base64": {"alphabet": _BASE64_ALPHABET, "width": 6, "quantum": 4},
    "base64url": {"alphabet": _BASE64URL_ALPHABET, "width": 6, "quantum": 4},
}

_HEX_DATA_RE = re.compile(r"^[0-9a-fA-F]*$")


class PemCodecError(ValueError):
    """Raised when an input case or function argument violates the schema."""


def _require_bool(value, name):
    if not isinstance(value, bool):
        raise PemCodecError(f"{name} must be a boolean, got {type(value).__name__}")
    return value


def _require_encoding(encoding):
    if encoding not in ENCODINGS:
        raise PemCodecError(
            f"unknown encoding {encoding!r}; expected one of {', '.join(ENCODINGS)}"
        )
    return encoding


def _decode_error(encoding, code):
    return {
        "ok": False,
        "encoding": encoding,
        "data_hex": None,
        "byte_length": None,
        "error_code": code,
    }


def _encode_groups(raw, width):
    """Pack bytes into ``width``-bit symbols (MSB first, zero fill tail)."""
    groups = []
    buffer = 0
    bits = 0
    mask = (1 << width) - 1
    for byte in raw:
        buffer = (buffer << 8) | byte
        bits += 8
        while bits >= width:
            bits -= width
            groups.append((buffer >> bits) & mask)
            buffer &= (1 << bits) - 1 if bits else 0
    if bits:
        # Remaining bits occupy the high positions of the final symbol;
        # the unused low bits are zero (canonical encoding).
        groups.append((buffer << (width - bits)) & mask)
    return groups


def encode_bytes(encoding, data_hex, padding=True, lowercase=False):
    """Encode hex bytes into the requested RFC 4648 encoding."""
    _require_encoding(encoding)
    if not isinstance(data_hex, str):
        raise PemCodecError("data_hex must be a string")
    _require_bool(padding, "padding")
    _require_bool(lowercase, "lowercase")
    if not _HEX_DATA_RE.fullmatch(data_hex) or len(data_hex) % 2:
        raise PemCodecError("data_hex must be an even-length ASCII hex string")
    try:
        raw = bytes.fromhex(data_hex)
    except ValueError as exc:  # pragma: no cover - regex above guards this
        raise PemCodecError(f"invalid data_hex: {exc}") from exc

    if encoding == "base16":
        encoded = raw.hex()
        if lowercase:
            encoded = encoded.lower()
        else:
            encoded = encoded.upper()
        return {"ok": True, "encoding": encoding, "encoded": encoded, "byte_length": len(raw)}

    spec = _SPECS[encoding]
    alphabet = spec["alphabet"]
    width = spec["width"]
    quantum = spec["quantum"]
    groups = _encode_groups(raw, width)
    encoded = "".join(alphabet[index] for index in groups)
    if padding:
        encoded += "=" * ((-len(groups)) % quantum)
    return {"ok": True, "encoding": encoding, "encoded": encoded, "byte_length": len(raw)}


def _base16_nibble(ch, case_insensitive):
    """Return the nibble value for a base16 char, or ``None`` if invalid."""
    if "0" <= ch <= "9":
        return ord(ch) - ord("0")
    if "A" <= ch <= "F":
        return ord(ch) - ord("A") + 10
    if case_insensitive and "a" <= ch <= "f":
        return ord(ch) - ord("a") + 10
    return None


def _symbol_index(encoding, ch, case_insensitive):
    """Map one data character to its alphabet index, or ``None``."""
    if encoding == "base16":
        return _base16_nibble(ch, case_insensitive)
    spec = _SPECS[encoding]
    alphabet = spec["alphabet"]
    index = alphabet.find(ch)
    if index >= 0:
        return index
    if case_insensitive and encoding in ("base32", "base32hex") and "a" <= ch <= "z":
        return alphabet.find(ch.upper())
    return None


def _decode_base16(text, case_insensitive):
    nibbles = []
    for ch in text:
        nibble = _base16_nibble(ch, case_insensitive)
        if nibble is None:
            return None, ERR_INVALID_CHAR
        nibbles.append(nibble)
    if len(nibbles) % 2:
        return None, ERR_ODD_LENGTH
    raw = bytes((nibbles[i] << 4) | nibbles[i + 1] for i in range(0, len(nibbles), 2))
    return raw, None


def _decode_generic(encoding, text, padding_mode, case_insensitive, strict_canonical):
    spec = _SPECS[encoding]
    width = spec["width"]
    quantum = spec["quantum"]

    # '=' may only appear as a contiguous suffix: any non-'=' after the
    # first padding character is a padding violation.
    first_pad = text.find("=")
    if first_pad >= 0:
        pad_suffix = text[first_pad:]
        if any(ch != "=" for ch in pad_suffix):
            return _decode_error(encoding, ERR_INVALID_PADDING)
        pad_count = len(pad_suffix)
        body = text[:first_pad]
    else:
        pad_count = 0
        body = text

    # Alphabet isolation / case policy. Every data character is checked
    # before length-remainder or padding-count rules are evaluated.
    indices = []
    for ch in body:
        index = _symbol_index(encoding, ch, case_insensitive)
        if index is None:
            return _decode_error(encoding, ERR_INVALID_CHAR)
        indices.append(index)

    body_len = len(indices)
    remainder = body_len % quantum
    if encoding in ("base64", "base64url"):
        # Valid unpadded remainders are 0, 2, 3 (required pads 0, 2, 1);
        # remainder 1 can never form a byte-aligned final quantum.
        if remainder == 1:
            return _decode_error(encoding, ERR_INVALID_PADDING)
    else:
        # Base32 families: valid remainders 0, 2, 4, 5, 7
        # (required pads 0, 6, 4, 3, 1); remainders 1, 3, 6 are impossible.
        if remainder in (1, 3, 6):
            return _decode_error(encoding, ERR_INVALID_PADDING)
    required_pads = (quantum - remainder) % quantum

    if padding_mode == "required":
        if pad_count != required_pads:
            return _decode_error(encoding, ERR_INVALID_PADDING)
    elif padding_mode == "forbidden":
        if pad_count != 0:
            return _decode_error(encoding, ERR_INVALID_PADDING)
    elif padding_mode == "optional":
        if pad_count not in (0, required_pads):
            return _decode_error(encoding, ERR_INVALID_PADDING)
    else:  # pragma: no cover - validated by decode_bytes
        raise PemCodecError(f"unknown padding_mode {padding_mode!r}")

    # MSB-first bit packing. The loop emits every complete octet; the
    # leftover ``bits`` are the unused low bits of the final symbol.
    raw = bytearray()
    buffer = 0
    bits = 0
    for index in indices:
        buffer = (buffer << width) | index
        bits += width
        while bits >= 8:
            bits -= 8
            raw.append((buffer >> bits) & 0xFF)
            buffer &= (1 << bits) - 1 if bits else 0

    trailing_bits = bits
    if strict_canonical and trailing_bits and indices:
        unused_mask = (1 << trailing_bits) - 1
        if indices[-1] & unused_mask:
            return _decode_error(encoding, ERR_NON_CANONICAL_BITS)

    return {
        "ok": True,
        "encoding": encoding,
        "data_hex": bytes(raw).hex(),
        "byte_length": len(raw),
        "error_code": None,
    }


def decode_bytes(encoding, text, padding_mode="required", case_insensitive=False,
                 strict_canonical=True):
    """Decode an RFC 4648 text string under the strict validation rules."""
    _require_encoding(encoding)
    if not isinstance(text, str):
        raise PemCodecError("text must be a string")
    if padding_mode not in PADDING_MODES:
        raise PemCodecError(
            f"padding_mode must be one of {', '.join(PADDING_MODES)}, "
            f"got {padding_mode!r}"
        )
    _require_bool(case_insensitive, "case_insensitive")
    _require_bool(strict_canonical, "strict_canonical")

    if encoding == "base16":
        raw, error = _decode_base16(text, case_insensitive)
        if error is not None:
            return _decode_error(encoding, error)
        return {
            "ok": True,
            "encoding": encoding,
            "data_hex": raw.hex(),
            "byte_length": len(raw),
            "error_code": None,
        }

    return _decode_generic(
        encoding, text, padding_mode, case_insensitive, strict_canonical
    )

