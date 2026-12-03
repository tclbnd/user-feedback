"""Content-Defined Chunking (CDC) helpers for cdcsync.

The chunker operates on raw UTF-8 byte streams and uses a deterministic
256-entry Gear rolling hash.  The cutting rule is fully specified in
``README.md`` and is stable across Python runs (no randomness, no platform
dependence).
"""
import hashlib

__all__ = [
    "CDCSyncError",
    "GEAR_TABLE",
    "DEFAULT_MIN_SIZE",
    "DEFAULT_MAX_SIZE",
    "DEFAULT_MASK_BITS",
    "validate_chunk_config",
    "chunk_bytes",
    "chunk_text",
]


class CDCSyncError(ValueError):
    """Raised when CDC configuration or document payloads are invalid."""


DEFAULT_MIN_SIZE = 64
DEFAULT_MAX_SIZE = 512
DEFAULT_MASK_BITS = 7

_MASK32 = 0xFFFFFFFF

# Deterministic 256-entry Gear table derived from SHA-256.  Each entry is the
# big-endian unsigned 32-bit integer formed from the first four digest bytes of
# ``sha256("cdcsync-gear-v1:<byte>")``.
GEAR_TABLE = tuple(
    int.from_bytes(
        hashlib.sha256(f"cdcsync-gear-v1:{b}".encode("ascii")).digest()[:4],
        "big",
    )
    for b in range(256)
)


def validate_chunk_config(min_size=DEFAULT_MIN_SIZE,
                          max_size=DEFAULT_MAX_SIZE,
                          mask_bits=DEFAULT_MASK_BITS):
    """Validate the CDC config contract.

    Booleans are rejected even though ``bool`` is a subclass of ``int``;
    floats (including whole-valued ``64.0``) and any other non-int type are
    rejected too.  Raises :class:`CDCSyncError` on violation.
    """
    fields = (
        ("min_size", min_size),
        ("max_size", max_size),
        ("mask_bits", mask_bits),
    )
    for name, value in fields:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CDCSyncError(
                "config field " + repr(name)
                + " must be an integer, got " + type(value).__name__
            )
    if not (0 < min_size <= max_size):
        raise CDCSyncError(
            "invalid chunk size range: require 0 < min_size ("
            + str(min_size) + ") <= max_size (" + str(max_size) + ")"
        )
    if not (1 <= mask_bits <= 31):
        raise CDCSyncError(
            "invalid mask_bits=" + str(mask_bits)
            + ": require 1 <= mask_bits <= 31"
        )
    return min_size, max_size, mask_bits


def _as_bytes(data):
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    raise CDCSyncError(
        "chunk_bytes expects bytes-like data, got " + type(data).__name__
    )


def chunk_bytes(data, min_size=DEFAULT_MIN_SIZE, max_size=DEFAULT_MAX_SIZE,
                mask_bits=DEFAULT_MASK_BITS):
    """Split a raw byte stream into content-defined chunks.

    Returns a list of ``{"index", "offset", "size", "hash"}`` dicts where
    ``hash`` is the SHA-256 hex digest of the exact chunk bytes.  The
    algorithm is the deterministic Gear CDC rule documented in README.md.
    """
    min_size, max_size, mask_bits = validate_chunk_config(
        min_size, max_size, mask_bits
    )
    raw = _as_bytes(data)
    n = len(raw)
    if n == 0:
        return []

    mask = (1 << mask_bits) - 1
    chunks = []
    start = 0
    index = 0

    while start < n:
        # Tail remainder at or below the minimum block length is emitted as
        # the final (possibly undersized) chunk.
        if n - start <= min_size:
            end = n
        else:
            limit = min(start + max_size, n)
            fp = 0
            end = limit
            for pos in range(start, limit):
                byte = raw[pos]
                fp = ((fp << 1) + GEAR_TABLE[byte]) & _MASK32
                length = pos - start + 1
                if length >= min_size and (fp & mask) == 0:
                    end = pos + 1
                    break

        piece = raw[start:end]
        chunks.append({
            "index": index,
            "offset": start,
            "size": end - start,
            "hash": hashlib.sha256(piece).hexdigest(),
        })
        index += 1
        start = end

    return chunks


def chunk_text(content, min_size=DEFAULT_MIN_SIZE, max_size=DEFAULT_MAX_SIZE,
               mask_bits=DEFAULT_MASK_BITS):
    """Encode text as UTF-8 and run :func:`chunk_bytes` on the byte stream."""
    if not isinstance(content, str):
        raise CDCSyncError(
            "chunk_text expects str content, got " + type(content).__name__
        )
    return chunk_bytes(
        content.encode("utf-8"), min_size, max_size, mask_bits
    )
