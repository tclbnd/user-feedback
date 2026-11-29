"""Microsoft Paint (``.msp``) monochrome bitmap decoder.

Two header signatures exist historically:

* ``DanM`` -- MSP version 1: the 32-byte header is followed directly by the
  packed 1-bit bitmap, ``height`` rows of ``ceil(width / 8)`` bytes.
* ``LinS`` -- MSP version 2: the header is followed by ``height`` little
  endian ``u16`` compressed scanline lengths, then the RLE stream.

The RLE encoding used by v2 works per scanline (row boundaries come from the
length table, never from the stream itself):

* ``0x00``        end of scanline;
* ``0x01..0x7F``  literal run: the next ``n + 1`` bytes are copied verbatim;
* ``0x80..0xFF``  repeat run: the next byte is emitted ``257 - n`` times.

Bits inside every packed byte are stored MSB-first, so bit 7 of byte *k* is
the leftmost pixel of that byte; a set bit means a white (255) pixel and a
clear bit means black (0).
"""

import struct
import zlib

MAGIC_V1 = b"DanM"
MAGIC_V2 = b"LinS"
HEADER_SIZE = 32
# Sanity ceilings so a corrupt dimension field cannot trigger a huge
# allocation; real historical MSP artwork is far smaller.
MAX_DIMENSION = 32767
MAX_PIXELS = 64 * 1024 * 1024

__all__ = ["MspError", "parse", "MAGIC_V1", "MAGIC_V2", "HEADER_SIZE"]


class MspError(ValueError):
    """Raised when an MSP file is malformed or fails a consistency check."""


def _u16_words(data):
    """Return the 16 little-endian u16 words making up the 32-byte header."""
    if len(data) < HEADER_SIZE:
        raise MspError(
            "file is shorter than the 32-byte MSP header (got %d bytes)"
            % len(data)
        )
    return struct.unpack("<16H", data[:HEADER_SIZE])


def _check_checksum(words):
    """Validate the header checksum.

    The 32-byte header holds twelve meaningful little-endian u16 words at
    offsets 0..23 (signature, dimensions, aspect and printer fields), the
    checksum u16 at offset 24, and six padding bytes.  The checksum equals
    the XOR of those first twelve words.
    """
    expected = words[12]
    actual = 0
    for word in words[:12]:
        actual ^= word
    if actual != expected:
        raise MspError(
            "header checksum mismatch: stored 0x%04x, computed 0x%04x"
            % (expected, actual)
        )


def _unpack_rows(width, height, packed):
    """Expand packed MSB-first 1-bit rows into a white=255/black=0 matrix."""
    stride = (width + 7) // 8
    pixels = bytearray(width * height)
    white = 0
    for y in range(height):
        row_base = y * stride
        out_base = y * width
        for byte_index in range(stride):
            value = packed[row_base + byte_index]
            # MSB of each packed byte holds the leftmost pixel of the group.
            base_x = byte_index * 8
            for bit in range(8):
                x = base_x + bit
                if x >= width:
                    break
                if (value >> (7 - bit)) & 1:
                    pixels[out_base + x] = 255
                    white += 1
    return pixels, white


def _decode_v1(data, width, height):
    stride = (width + 7) // 8
    need = stride * height
    body = data[HEADER_SIZE:]
    if len(body) < need:
        raise MspError(
            "v1 raw bitmap truncated: need %d bytes, have %d"
            % (need, len(body))
        )
    packed = body[:need]
    return _unpack_rows(width, height, packed)


def _decode_v2(data, width, height):
    """Decode the v2 row-length table and per-row RLE scanlines."""
    stride = (width + 7) // 8
    table_size = height * 2
    table_end = HEADER_SIZE + table_size
    if len(data) < table_end:
        raise MspError(
            "v2 row-length table truncated: need %d table bytes, file has %d"
            % (table_size, len(data) - HEADER_SIZE)
        )
    row_lengths = struct.unpack_from("<%dH" % height, data, HEADER_SIZE)

    stream = data[table_end:]
    total = sum(row_lengths)
    if total > len(stream):
        raise MspError(
            "v2 compressed stream truncated: table claims %d bytes, have %d"
            % (total, len(stream))
        )

    packed = bytearray(stride * height)
    offset = 0
    for row, length in enumerate(row_lengths):
        segment = stream[offset:offset + length]
        offset += length
        out = bytearray(stride)
        produced = 0
        i = 0
        while i < length:
            control = segment[i]
            i += 1
            if control == 0x00:
                # End of scanline: nothing may follow it within the segment.
                if i != length:
                    raise MspError(
                        "v2 row %d: %d stray byte(s) after end-of-line marker"
                        % (row, length - i)
                    )
                break
            if control <= 0x7F:
                count = control + 1  # literal run
                if i + count > length:
                    raise MspError(
                        "v2 row %d: literal run of %d byte(s) overruns its "
                        "scanline segment" % (row, count)
                    )
                if produced + count > stride:
                    raise MspError(
                        "v2 row %d: literal run overflows the %d-byte "
                        "scanline" % (row, stride)
                    )
                out[produced:produced + count] = segment[i:i + count]
                produced += count
                i += count
            else:
                count = 257 - control  # repeat run, 2..129 bytes
                if i >= length:
                    raise MspError(
                        "v2 row %d: repeat run is missing its value byte"
                        % row
                    )
                if produced + count > stride:
                    raise MspError(
                        "v2 row %d: repeat run of %d byte(s) overflows the "
                        "%d-byte scanline" % (row, count, stride)
                    )
                value = segment[i]
                i += 1
                out[produced:produced + count] = bytes([value]) * count
                produced += count
        # A short scanline is padded with zero (black) bytes to the stride.
        packed[row * stride:(row + 1) * stride] = out
    return _unpack_rows(width, height, packed)


def parse(data):
    """Parse an MSP byte string and return a summary of the bitmap.

    Returns a dict with ``version``, ``width``, ``height``, ``aspect``,
    ``white`` and a lower-case ``picture_crc32`` hex string.  Raises
    :class:`MspError` on any structural inconsistency.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MspError("input must be bytes-like")
    data = bytes(data)
    if len(data) < HEADER_SIZE:
        raise MspError(
            "file is shorter than the 32-byte MSP header (got %d bytes)"
            % len(data)
        )

    signature = bytes(data[:4])
    if signature == MAGIC_V1:
        version = 1
    elif signature == MAGIC_V2:
        version = 2
    else:
        raise MspError(
            "not a Microsoft Paint file: bad signature %r" % signature
        )

    words = _u16_words(data)
    _check_checksum(words)

    # Word layout: 0-1 signature, 2 width, 3 height, 4/5 aspect, 6-11 the six
    # printer fields, 12 checksum, 13-15 padding.
    width, height = words[2], words[3]
    x_aspect, y_aspect = words[4], words[5]
    if width == 0 or height == 0:
        raise MspError("empty picture: width and height must be non-zero")
    if width > MAX_DIMENSION or height > MAX_DIMENSION:
        raise MspError(
            "picture dimensions %dx%d exceed the %d pixel sanity limit"
            % (width, height, MAX_DIMENSION)
        )
    if width * height > MAX_PIXELS:
        raise MspError(
            "picture of %d pixels exceeds the %d pixel sanity limit"
            % (width * height, MAX_PIXELS)
        )

    if version == 1:
        pixels, white = _decode_v1(data, width, height)
    else:
        pixels, white = _decode_v2(data, width, height)

    return {
        "version": version,
        "width": width,
        "height": height,
        "aspect": [x_aspect, y_aspect],
        "white": white,
        "picture_crc32": "%08x" % zlib.crc32(pixels),
    }
