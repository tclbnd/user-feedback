"""Winnov WNV1 video streams (.wnv1): VLC and YUV422P delta decoder."""
import struct
import zlib

MAGIC = b"WNV1SEQ0"

CODE_TAB = (
    (7, 1), (8, 3), (6, 3), (9, 4), (5, 4), (10, 5), (4, 5),
    (11, 6), (3, 6), (12, 7), (2, 7), (13, 8), (1, 8), (14, 9),
    (0, 9), (15, 8),
)


def _build_vlc():
    code = 0
    entries = []
    for sym_p7, length in CODE_TAB:
        raw = code >> (32 - length)
        entries.append((raw, length, sym_p7 - 7))
        code += 1 << (32 - length)
    return entries


VLC_ENTRIES = _build_vlc()


class WnvError(ValueError):
    pass


class BeBits:
    def __init__(self, d):
        self.d = d
        self.p = 0
        self.total = len(d) * 8

    def get(self, n):
        v = 0
        for _ in range(n):
            bit = (self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1 if self.p < self.total else 0
            v = (v << 1) | bit
            self.p += 1
        return v

    def get_vlc(self):
        acc = 0
        for bits in range(1, 10):
            acc = (acc << 1) | self.get(1)
            for code, length, sym in VLC_ENTRIES:
                if length == bits and code == acc:
                    return sym
        return 0


def _get_code(gb, shift, base):
    sym = gb.get_vlc()
    if sym == 8:
        return (gb.get(8 - shift) << shift) & 0xFF
    return (base + sym * (1 << shift)) & 0xFF


def decode_frame(pkt, w, h):
    if len(pkt) < 8:
        raise WnvError("WNV1 packet too small")
    shift = max(1, min(4, 8 - (pkt[2] >> 4)))
    gb = BeBits(pkt[8:])
    y_plane = bytearray(w * h)
    u_plane = bytearray((w // 2) * h)
    v_plane = bytearray((w // 2) * h)
    half = w // 2
    for j in range(h):
        prev_y = prev_u = prev_v = 0
        y_off = j * w
        c_off = j * half
        for i in range(half):
            y0 = _get_code(gb, shift, prev_y)
            y_plane[y_off + i * 2] = y0
            prev_u = u_plane[c_off + i] = _get_code(gb, shift, prev_u)
            prev_y = y_plane[y_off + i * 2 + 1] = _get_code(gb, shift, prev_y)
            prev_v = v_plane[c_off + i] = _get_code(gb, shift, prev_v)
    return bytes(y_plane) + bytes(u_plane) + bytes(v_plane)


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise WnvError("not a WNV1 stream")
    w, h, count = struct.unpack_from("<HHH", data, 8)
    if w <= 1 or not h or (w & 1):
        raise WnvError("invalid dimensions")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise WnvError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise WnvError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            yuv = decode_frame(pkt, w, h)
            frames.append({"ok": True, "crc32": "%08x" % zlib.crc32(yuv)})
        except WnvError:
            frames.append({"ok": False, "crc32": None})
    return {"width": w, "height": h, "frames": frames}
