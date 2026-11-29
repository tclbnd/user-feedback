"""Winnov WNV1 video streams (.wnv1): VLC and YUV422P delta decoder."""
import struct
import zlib

MAGIC = b"WNV1SEQ0"

# (symbol + 7, code length) pairs in canonical VLC order, matching the
# WNV1 code table.  Symbol 8 is the escape (explicit magnitude) code.
CODE_TAB = (
    (7, 1), (8, 3), (6, 3), (9, 4), (5, 4), (10, 5), (4, 5),
    (11, 6), (3, 6), (12, 7), (2, 7), (13, 8), (1, 8), (14, 9),
    (0, 9), (15, 8),
)


def _build_vlc():
    """Build the canonical VLC table for a little-endian bitstream.

    The canonical codes are assigned MSB-first and then bit-reversed
    within each code length so they can be matched against a stream
    consumed LSB-first.
    """
    entries = []
    code = 0
    for sym_p7, length in CODE_TAB:
        msb = code >> (32 - length)
        le = int(bin(msb)[2:].zfill(length)[::-1], 2)
        entries.append((le, length, sym_p7 - 7))
        code += 1 << (32 - length)
    return entries


VLC_ENTRIES = _build_vlc()


class WnvError(ValueError):
    pass


class LeBits:
    """Little-endian (LSB-first) bit reader over a bytes-like buffer."""

    def __init__(self, d):
        self.d = d
        self.p = 0
        self.total = len(d) * 8

    def get(self, n):
        v = 0
        for k in range(n):
            if self.p >= self.total:
                raise WnvError("bitstream overrun: packet truncated")
            v |= ((self.d[self.p >> 3] >> (self.p & 7)) & 1) << k
            self.p += 1
        return v

    def get_vlc(self):
        acc = 0
        for bits in range(1, 10):
            acc |= self.get(1) << (bits - 1)
            for code, length, sym in VLC_ENTRIES:
                if length == bits and code == acc:
                    return sym
        raise WnvError("invalid VLC code")


def _get_code(gb, shift, base):
    """Decode one sample: delta from ``base`` or an explicit magnitude."""
    sym = gb.get_vlc()
    if sym == 8:
        # Escape: an absolute magnitude, low ``shift`` bits are zero.
        return (gb.get(8 - shift) << shift) & 0xFF
    return (base + sym * (1 << shift)) & 0xFF


def decode_frame(pkt, w, h):
    if len(pkt) < 8:
        raise WnvError("WNV1 packet too small")
    quant = pkt[2] >> 4
    if quant == 0:
        raise WnvError("invalid quantisation nibble 0")
    # Quantisation step is 2 ** (quant - 3); nibble 6 -> shift 3 etc.
    shift = quant - 3
    gb = LeBits(pkt[8:])
    y_plane = bytearray(w * h)
    u_plane = bytearray((w // 2) * h)
    v_plane = bytearray((w // 2) * h)
    half = w // 2
    # Predictors are initialised once and carried across every row so the
    # delta coding continues at line boundaries instead of resetting to 0.
    prev_y = prev_u = prev_v = 0
    for j in range(h):
        y_off = j * w
        c_off = j * half
        for i in range(half):
            y0 = _get_code(gb, shift, prev_y)
            y_plane[y_off + i * 2] = y0
            prev_y = y0
            u = _get_code(gb, shift, prev_u)
            u_plane[c_off + i] = u
            prev_u = u
            y1 = _get_code(gb, shift, prev_y)
            y_plane[y_off + i * 2 + 1] = y1
            prev_y = y1
            v = _get_code(gb, shift, prev_v)
            v_plane[c_off + i] = v
            prev_v = v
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
