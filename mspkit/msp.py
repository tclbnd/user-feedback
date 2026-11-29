"""Microsoft Paint (.msp) monochrome bitmaps: decode bitmap rows to grayscale bytes."""
import struct
import zlib


class MspError(ValueError):
    pass


def parse(data):
    if len(data) <= 32 or data[:4] not in (b"DanM", b"LinS"):
        raise MspError("not a Microsoft Paint file")
    w, h, x_asp, y_asp = struct.unpack_from("<4H", data, 4)
    if not w or not h:
        raise MspError("empty picture")
    if data[:4] == b"LinS":
        raise MspError("MSP v2 compressed bitmaps are not supported")
    stride = (w + 7) // 8
    body = data[32:]
    need = stride * h
    if len(body) < need:
        raise MspError("raw bitmap is truncated")
    packed = body[:need]
    pixels = bytearray(w * h)
    white = 0
    for y in range(h):
        base = y * stride
        row_p = y * w
        for x in range(w):
            bit = (packed[base + (x >> 3)] >> (x & 7)) & 1
            if bit:
                pixels[row_p + x] = 255
                white += 1
    return {
        "version": 1,
        "width": w,
        "height": h,
        "aspect": [x_asp, y_asp],
        "white": white,
        "picture_crc32": "%08x" % zlib.crc32(pixels),
    }
