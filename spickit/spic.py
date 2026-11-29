"""Softimage PIC raster image decoder."""
import struct
import zlib

MAGIC = 0x5380F634
ID_TAG = b"PICT"
HEADER_SIZE = 104


class SpicError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE + 4:
        raise SpicError("truncated Softimage PIC header")
    data = bytes(data)
    magic, version = struct.unpack_from(">If", data, 0)
    if magic != MAGIC:
        raise SpicError("bad Softimage PIC magic")
    width, height, ratio, fields, pad = struct.unpack_from(">HHfHH", data, 92)
    chained, size, pkt_type, ch_mask = struct.unpack_from(">BBBB", data, HEADER_SIZE)
    if chained != 0 or pkt_type != 0 or ch_mask != 0xE0:
        raise SpicError("only single uncompressed RGB packet is currently supported")
    pos = HEADER_SIZE + 4
    canvas = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            off = (y * width + x) * 4
            canvas[off] = data[pos]
            canvas[off + 1] = data[pos + 1]
            canvas[off + 2] = data[pos + 2]
            canvas[off + 3] = 255
            pos += 3
    return {
        "width": width,
        "height": height,
        "fields": fields,
        "packet_count": 1,
        "has_alpha": False,
        "pixels": width * height,
        "first_row": [list(canvas[i * 4 : i * 4 + 4]) for i in range(min(width, 8))],
        "picture_crc32": f"{zlib.crc32(canvas) & 0xFFFFFFFF:08x}",
    }
