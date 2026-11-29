"""Shared builders and an independent reference decoder for the test suite."""
import struct

HEADER_SIZE = 32


def make_header(magic, width, height, x_aspect=1, y_aspect=1,
                printers=(0, 0, 0, 0, 0, 0), checksum=None,
                padding=b"\x00" * 6):
    """Assemble a 32-byte MSP header.

    ``checksum`` may be supplied to deliberately corrupt the checksum field.
    """
    if isinstance(magic, str):
        magic = magic.encode("ascii")
    sig = struct.unpack("<2H", magic)
    words = [sig[0], sig[1], width, height, x_aspect, y_aspect]
    words.extend(printers)
    assert len(words) == 12
    if checksum is None:
        checksum = 0
        for word in words:
            checksum ^= word
    return struct.pack("<13H", *(words + [checksum])) + padding


def make_v1(width, height, packed_rows, **header_kwargs):
    return make_header(b"DanM", width, height, **header_kwargs) + bytes(packed_rows)


def make_v2(width, height, segments, **header_kwargs):
    """Build a v2 file from per-row compressed segment byte strings."""
    assert len(segments) == height
    blob = make_header(b"LinS", width, height, **header_kwargs)
    blob += struct.pack("<%dH" % height, *[len(s) for s in segments])
    for segment in segments:
        blob += bytes(segment)
    return blob


def reference_pixels(width, height, packed, lsb_first=False):
    """Independent MSB-first (or deliberately reversed) 1-bit expansion."""
    stride = (width + 7) // 8
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            value = packed[y * stride + (x >> 3)]
            shift = (x & 7) if lsb_first else (7 - (x & 7))
            pixels.append(255 if ((value >> shift) & 1) else 0)
    return pixels


def count_white(pixels):
    return sum(1 for value in pixels if value == 255)
