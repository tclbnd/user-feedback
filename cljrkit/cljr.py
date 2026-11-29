"""Cirrus Logic AccuPak (CLJR) YUV411P video decoder.

Bitstream layout follows FFmpeg's cljrdec: each group of 4 pixels is
stored as one 32-bit big-endian word read MSB-first:

    5 bits Y[x+3] | 5 bits Y[x+2] | 5 bits Y[x+1] | 5 bits Y[x+0]
    | 6 bits Cb   | 6 bits Cr

Luma samples are expanded to 8 bits with ``v << 3`` and chroma with
``v << 2`` (matching FFmpeg's cljrdec). Widths that are not a multiple
of 4 decode a final partial group whose excess pixels are cropped.
"""
import struct
import zlib

__all__ = ["CljrError", "parse", "decode_frame"]


class CljrError(ValueError):
    pass


def _expand5(v):
    return (v & 0x1F) << 3


def _expand6(v):
    return (v & 0x3F) << 2


def decode_frame(buf, width, height):
    """Decode one CLJR frame into (Y, U, V) 8-bit plane bytearrays.

    Y is width*height samples (cropped to the real width), U and V are
    chroma_width*height samples with chroma_width = (width + 3) // 4.
    """
    if width <= 0 or height <= 0:
        raise CljrError("invalid frame dimensions %dx%d" % (width, height))
    chroma_width = (width + 3) // 4
    row_bytes = chroma_width * 4
    needed = row_bytes * height
    if len(buf) < needed:
        raise CljrError(
            "truncated frame: need %d bytes, got %d" % (needed, len(buf)))

    y_plane = bytearray(width * height)
    u_plane = bytearray(chroma_width * height)
    v_plane = bytearray(chroma_width * height)

    pos = 0
    for row in range(height):
        y_base = row * width
        c_base = row * chroma_width
        for group in range(chroma_width):
            (word,) = struct.unpack_from(">I", buf, pos)
            pos += 4
            # MSB-first: Y3, Y2, Y1, Y0, Cb, Cr (cljrdec pixel order)
            y3 = _expand5(word >> 27)
            y2 = _expand5(word >> 22)
            y1 = _expand5(word >> 17)
            y0 = _expand5(word >> 12)
            cb = _expand6(word >> 6)
            cr = _expand6(word)
            x = group * 4
            for i, lum in enumerate((y0, y1, y2, y3)):
                if x + i < width:  # crop partial group at odd widths
                    y_plane[y_base + x + i] = lum
            u_plane[c_base + group] = cb
            v_plane[c_base + group] = cr
    return y_plane, u_plane, v_plane


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CljrError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"CLJR":
        raise CljrError("missing CLJR container header")
    width, height, num_frames, reserved = struct.unpack_from("<HHHH", buf, 4)
    if reserved != 0:
        raise CljrError("reserved header field must be zero, got %d" % reserved)
    if width == 0 or height == 0:
        raise CljrError("invalid frame dimensions %dx%d" % (width, height))

    chroma_width = (width + 3) // 4
    frame_bytes = chroma_width * 4 * height

    y_all = bytearray()
    u_all = bytearray()
    v_all = bytearray()
    first_y = []
    frames = 0
    offset = 12
    for index in range(num_frames):
        if offset + 4 > len(buf):
            raise CljrError("truncated frame size for frame %d" % index)
        (frame_size,) = struct.unpack_from("<I", buf, offset)
        offset += 4
        if frame_size < frame_bytes:
            raise CljrError(
                "frame %d too small: %d bytes, need %d"
                % (index, frame_size, frame_bytes))
        if offset + frame_size > len(buf):
            raise CljrError(
                "truncated frame %d: %d of %d bytes available"
                % (index, len(buf) - offset, frame_size))
        y, u, v = decode_frame(buf[offset:offset + frame_size], width, height)
        offset += frame_size
        if index == 0:
            first_y = list(y[:8])
        y_all += y
        u_all += u
        v_all += v
        frames += 1
    if offset != len(buf):
        raise CljrError(
            "%d trailing bytes after last frame" % (len(buf) - offset))

    def crc(*parts):
        value = 0
        for part in parts:
            value = zlib.crc32(part, value)
        return "%08x" % value

    return {
        "width": width,
        "height": height,
        "chroma_width": chroma_width,
        "frames": frames,
        "first_y": first_y,
        "y_crc32": crc(y_all),
        "u_crc32": crc(u_all),
        "v_crc32": crc(v_all),
        "crc32": crc(y_all, u_all, v_all),
    }
