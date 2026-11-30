"""Miro VideoXL streams (.vixl): word-swapped dword unpacking, YUV411P delta decoding."""
import struct
import zlib

MAGIC = b"VIXLSEQ0"

XL_TABLE = (
    0, 1, 2, 3, 4, 5, 6, 7,
    8, 9, 12, 15, 20, 25, 34, 46,
    64, 82, 94, 103, 108, 113, 116, 119,
    120, 121, 122, 123, 124, 125, 126, 127,
)


class VixlError(ValueError):
    pass


def decode_frame(pkt, w, h):
    if len(pkt) < w * h:
        raise VixlError("VideoXL packet too small")
    y_plane = bytearray(w * h)
    u_plane = bytearray((w // 4) * h)
    v_plane = bytearray((w // 4) * h)
    q = w // 4
    base = 0
    for i in range(h):
        ptr = base
        y3 = c0 = c1 = 0
        yo = i * w
        co = i * q
        for j in range(0, w, 4):
            # value is stored in a LE dword with the 16-bit words swapped
            val = struct.unpack_from("<I", pkt, ptr)[0]
            ptr += 4
            val = ((val >> 16) & 0xFFFF) | ((val & 0xFFFF) << 16)
            if j == 0:
                # first group of a line starts from an absolute level
                y0 = (val & 0x1F) << 2
            else:
                y0 = y3 + XL_TABLE[val & 0x1F]
            val >>= 5
            y1 = y0 + XL_TABLE[val & 0x1F]
            val >>= 5
            y2 = y1 + XL_TABLE[val & 0x1F]
            val >>= 5
            if w % 4:
                y3 = y2 + XL_TABLE[val & 0x1F]
            else:
                y3 = y0 + XL_TABLE[val & 0x1F]
            val >>= 5
            c0 += XL_TABLE[val & 0x1F]
            val >>= 5
            c1 += XL_TABLE[val & 0x1F]
            y_plane[yo + j] = (y0 << 1) & 0xFF
            y_plane[yo + j + 1] = (y1 << 1) & 0xFF
            y_plane[yo + j + 2] = (y2 << 1) & 0xFF
            y_plane[yo + j + 3] = (y3 << 1) & 0xFF
            u_plane[co + (j >> 2)] = (c0 << 1) & 0xFF
            v_plane[co + (j >> 2)] = (c1 << 1) & 0xFF
        base += w
    return bytes(y_plane) + bytes(u_plane) + bytes(v_plane)


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise VixlError("not a VideoXL stream")
    w, h, count = struct.unpack_from("<HHH", data, 8)
    if not w or not h or (w % 4):
        raise VixlError("width must be a non-zero multiple of 4")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise VixlError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise VixlError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            yuv = decode_frame(pkt, w, h)
            frames.append({"ok": True, "crc32": "%08x" % zlib.crc32(yuv)})
        except VixlError:
            frames.append({"ok": False, "crc32": None})
    return {"width": w, "height": h, "frames": frames}
