"""PGX (.pgx) JPEG2000 conformance grayscale component decoder.

This module implements the PGX component-image container described by
ISO/IEC 15444-4.  A PGX file is a short ASCII header followed by the raw
component samples::

    PG ML + 12 3 2<EOL><12 bytes of sample data>

The five header fields are, in order, the magic ``PG``, the byte order of
every multi-byte sample (``ML`` = most-significant byte first, ``LM`` =
least-significant byte first), the component sign (``+`` unsigned or ``-``
two's-complement signed), the sample precision in bits (1..16), the component
width in pixels and the component height in rows.  Samples with a precision of
at most eight bits occupy one byte; wider samples occupy two bytes.  Only the
low ``depth`` bits of each sample container are significant.

``parse`` normalizes the samples into an unsigned, full-scale raster:

* only the low ``depth`` bits of each sample container are significant; any
  extra high bits are masked off;
* an unsigned sample is used as-is;
* a signed sample is re-mapped from its two's-complement range
  ``[-2**(depth-1), 2**(depth-1)-1]`` onto ``[0, 2**depth-1]`` by adding the
  bias ``2**(depth-1)`` (the inverse of the mapping used when encoding);
* the unsigned result is left-aligned in the destination container, i.e.
  shifted by ``(container_bits - depth)``, so the component's full scale fills
  the most-significant bits of the container instead of only its low bits.

The destination container is ``GRAY8`` for ``depth <= 8`` and little-endian
``GRAY16LE`` for ``9 <= depth <= 16``.  Left-aligning ("bit-width alignment")
keeps the relative magnitude of the samples, makes the normalized raster
independent of the source byte order and precision, and matches the convention
used by JPEG2000 reference tools when rendering components to 8/16-bit rasters.
"""

from array import array
import re
import sys
import zlib

__all__ = ["PgxError", "parse"]


class PgxError(ValueError):
    """Raised when a PGX header or sample payload is malformed."""


# A PGX header is a single ASCII line.  Horizontal whitespace of any kind and
# of any length may separate the fields, the sign may be glued to the
# precision ("+12"), separated from it ("- 12") or omitted (unsigned), and a
# conforming reader accepts LF, CRLF and lone CR line endings.  Anything else
# is rejected rather than silently reinterpreted.
_HEADER_RE = re.compile(
    rb"\A[ \t\v\f]*"
    rb"PG[ \t\v\f]+(ML|LM)[ \t\v\f]+"
    rb"([+-])?[ \t\v\f]*([0-9]{1,5})[ \t\v\f]+"
    rb"([0-9]{1,10})[ \t\v\f]+"
    rb"([0-9]{1,10})[ \t\v\f]*\Z"
)

# A valid header is a few dozen bytes.  Bounding the scan keeps a corrupt or
# completely unrelated file from being searched to the end for a newline.
_MAX_HEADER_BYTES = 4096

_MIN_DEPTH = 1
_MAX_DEPTH = 16

_NATIVE_LITTLE = sys.byteorder == "little"


def _split_header(data):
    """Return ``(header_line, payload_offset)`` for *data*.

    LF, CRLF and lone CR are accepted as terminators.  The terminator is not
    part of the returned header line and the payload starts right after it.
    """
    limit = min(len(data), _MAX_HEADER_BYTES)
    lf = data.find(b"\n", 0, limit)
    cr = data.find(b"\r", 0, limit)
    if cr < 0 or (0 <= lf < cr):
        if lf < 0:
            if limit == _MAX_HEADER_BYTES:
                raise PgxError("PGX header is too long or has no line terminator")
            raise PgxError("missing PGX header line terminator")
        return data[:lf], lf + 1
    # CR terminator, optionally followed by LF (CRLF).
    end = cr + 1
    if end < len(data) and data[end] == 0x0A:
        end += 1
    return data[:cr], end


def _parse_dimension(token, what):
    """Parse a positive decimal header field."""
    value = int(token)
    if value <= 0:
        raise PgxError("PGX %s must be positive, got %d" % (what, value))
    return value


def _normalize(raw, depth, signed, container_bits):
    """Map one raw sample container to its normalized unsigned value.

    The low ``depth`` bits of *raw* are interpreted as a two's-complement
    sample when *signed*, biased into ``[0, 2**depth - 1]`` and then aligned
    to the most-significant bits of the ``container_bits``-wide destination.
    """
    value = raw & ((1 << depth) - 1)
    if signed:
        half = 1 << (depth - 1)
        if value >= half:
            value -= 1 << depth
        value += half
    return value << (container_bits - depth)


def _table8(depth, signed):
    """256-entry translation table for one-byte sample containers."""
    return bytes(_normalize(raw, depth, signed, 8) for raw in range(256))


def _table16(depth, signed):
    """65536-entry lookup table for two-byte sample containers."""
    return array("H", (_normalize(raw, depth, signed, 16) for raw in range(65536)))


_TABLE_CACHE = {}


def _tables_for(depth, signed):
    """Return ``(table8, table16)`` for *depth*; only the relevant one is set.

    The lookup tables turn the per-sample masking and two's-complement biasing
    into a single indexed read; they are memoized per ``(depth, signed)``.
    """
    key = (depth, signed)
    tables = _TABLE_CACHE.get(key)
    if tables is None:
        if depth <= 8:
            tables = (_table8(depth, signed), None)
        else:
            tables = (None, _table16(depth, signed))
        _TABLE_CACHE[key] = tables
    return tables


def _decode_8bit(raw, depth, signed):
    """Normalize one-byte samples into a ``GRAY8`` buffer."""
    if depth == 8 and not signed:
        # Already an aligned unsigned GRAY8 raster; nothing to remap.
        pixels = raw
    else:
        table8, _ = _tables_for(depth, signed)
        pixels = raw.translate(table8)
    return pixels, pixels[0], pixels[-1]


def _decode_16bit(raw, depth, signed, little_endian):
    """Normalize two-byte samples into a little-endian ``GRAY16LE`` buffer."""
    samples = array("H")
    samples.frombytes(raw)
    # ``array`` reads in native byte order; swap exactly when the file order
    # differs from it.
    if _NATIVE_LITTLE != little_endian:
        samples.byteswap()

    if depth == _MAX_DEPTH and not signed:
        # Full-precision unsigned samples are already aligned.
        values = samples
    else:
        _, table16 = _tables_for(depth, signed)
        values = array("H", map(table16.__getitem__, samples))

    first, last = values[0], values[-1]
    if not _NATIVE_LITTLE:
        # ``tobytes`` emits native order; the documented output is LE.
        values.byteswap()
    return values.tobytes(), first, last


def parse(data):
    """Decode one PGX component image.

    :param data: complete contents of a ``.pgx`` file (bytes-like).
    :returns: a dict with the header attributes, the normalized first/last
        pixel values and the CRC-32 of the normalized raster.
    :raises PgxError: if the header, dimensions, precision or payload length
        are invalid.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("PGX data must be bytes-like")
    data = bytes(data)

    line, payload_offset = _split_header(data)
    match = _HEADER_RE.match(line)
    if match is None:
        raise PgxError("invalid or unsupported PGX header")

    order_token, sign, depth_token, width_token, height_token = match.groups()
    order = order_token.decode("ascii")
    signed = sign == b"-"
    depth = _parse_dimension(depth_token, "bit depth")
    width = _parse_dimension(width_token, "width")
    height = _parse_dimension(height_token, "height")

    if not _MIN_DEPTH <= depth <= _MAX_DEPTH:
        raise PgxError(
            "PGX bit depth must be between %d and %d, got %d"
            % (_MIN_DEPTH, _MAX_DEPTH, depth)
        )

    bytes_per_sample = 1 if depth <= 8 else 2
    expected = width * height * bytes_per_sample
    payload = data[payload_offset:]
    actual = len(payload)
    if actual != expected:
        if actual < expected:
            raise PgxError(
                "truncated PGX payload: expected %d bytes, got %d"
                % (expected, actual)
            )
        raise PgxError(
            "unexpected PGX trailing data: expected %d payload bytes, got %d"
            % (expected, actual)
        )

    if bytes_per_sample == 1:
        pixels, first, last = _decode_8bit(payload, depth, signed)
        bpp = 8
    else:
        pixels, first, last = _decode_16bit(
            payload, depth, signed, little_endian=(order == "LM")
        )
        bpp = 16

    return {
        "order": order,
        "signed": signed,
        "depth": depth,
        "bpp": bpp,
        "width": width,
        "height": height,
        "first_pixel": first,
        "last_pixel": last,
        "picture_crc32": "%08x" % zlib.crc32(pixels),
    }
