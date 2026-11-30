"""innoHeim/Rsupport RSCC screen capture (.rscc): tiled lossless decoder."""
import struct
import zlib

MAGIC = b"RSCCSEQ0"
TILE_SIZE = 8


class RsccError(ValueError):
    pass


def decode_frame(pkt, width, height, comp, canvas):
    if len(pkt) < 12:
        raise RsccError("RSCC packet too small")
    tiles_nb = struct.unpack_from("<H", pkt, 0)[0]
    if tiles_nb > 5:
        raise RsccError("more than 5 tiles is not supported")
    pos = 2
    if pos + tiles_nb * TILE_SIZE > len(pkt):
        raise RsccError("truncated tile table")
    tiles = []
    pixel_size = 0
    for _ in range(tiles_nb):
        x, y, w, h = struct.unpack_from("<HHHH", pkt, pos)
        pos += TILE_SIZE
        if w == 0 or h == 0 or x + w > width or y + h > height:
            raise RsccError("invalid or out-of-bounds tile")
        tiles.append((x, y, w, h))
        pixel_size += w * h * comp
    if pos + 1 > len(pkt):
        raise RsccError("truncated pixel size")
    packed_size = pkt[pos]
    pos += 1
    if packed_size != pixel_size:
        raise RsccError("compressed pixel payload is not supported")
    if pos + pixel_size > len(pkt):
        raise RsccError("insufficient pixel data")
    pixels = pkt[pos:pos + pixel_size]
    stride = width * comp
    off = 0
    for x, y, w, h in tiles:
        row_bytes = w * comp
        for r in range(h):
            dst_off = (y + r) * stride + x * comp
            canvas[dst_off:dst_off + row_bytes] = pixels[off:off + row_bytes]
            off += row_bytes
    return {
        "ok": True,
        "emitted": True,
        "keyframe": pixel_size == width * height * comp,
        "tiles": tiles_nb,
        "crc32": "%08x" % zlib.crc32(canvas),
    }


def parse(data):
    if len(data) < 15 or data[:8] != MAGIC:
        raise RsccError("not an RSCC sequence")
    width, height, bpp, count = struct.unpack_from("<HHBH", data, 8)
    if not width or not height or bpp not in (8, 16, 24, 32):
        raise RsccError("invalid RSCC header")
    comp = bpp // 8
    canvas = bytearray(width * height * comp)
    pos = 15
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise RsccError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise RsccError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height, comp, canvas))
        except RsccError:
            frames.append({"ok": False, "emitted": False, "keyframe": False, "tiles": 0, "crc32": None})
    return {"width": width, "height": height, "bpp": bpp, "frames": frames}
