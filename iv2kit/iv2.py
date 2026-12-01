"""Intel Indeo 2 (.iv2): RT21 VLC and YUV 4:1:0 video decoder.

The packet body (everything after the 48-byte header) is one little-endian
VLC bitstream shared by three planes: luma at full resolution followed by
the two chroma planes at quarter resolution (width/2 x height/2 each),
emitted in ``Y``, ``U``, ``V`` order.

Two symbol classes are produced by the VLC reader:

* ``1 .. 0x7F``: index of a pair of signed deltas in the active delta
  table.  The two deltas are accumulated onto a per-row predictor and
  written to two consecutive pixels.
* ``0x80 .. 0x8F``: a skip/copy marker.  ``run = (sym - 0x7F) * 2`` pixels
  are not coded.  On the first row of an inter frame they are copied from
  the reference frame; on later rows they are copied from the row directly
  above (intra vertical prediction / inter scaled prediction).  A skip on
  the first row of an intra frame keeps those zero-initialised pixels.

Every row restarts the horizontal predictor at zero, so on the first row a
delta chain describes horizontal differences, while below the first row the
combination of delta coding plus row copies realises Indeo 2's vertical
difference prediction.
"""
import struct
import zlib

from .tables import IR2_DELTA_TABLES, IR2_TAB

MAGIC = b"IR2VID00"
HEADER_SIZE = 48
VLC_MAX_BITS = 14


class Iv2Error(ValueError):
    pass


def _build_vlc():
    """Expand the canonical (symbol, length) list into an LSB-first table."""
    code = 0
    table = [None] * (1 << VLC_MAX_BITS)
    for sym, length in IR2_TAB:
        raw = code >> (32 - length)
        rev = 0
        for b in range(length):
            if raw & (1 << (length - 1 - b)):
                rev |= 1 << b
        step = 1 << length
        for v in range(rev, 1 << VLC_MAX_BITS, step):
            table[v] = (sym, length)
        code += 1 << (32 - length)
    return table


VLC_TABLE = _build_vlc()


class LeBits:
    """Little-endian bit reader with explicit end-of-stream detection."""

    def __init__(self, data):
        self.d = data
        self.p = 0
        self.total = len(data) * 8

    def left(self):
        return self.total - self.p

    def get_code(self):
        """Return one VLC symbol, or a negative value on a bad code."""
        if self.left() <= 0:
            return -1
        v = 0
        # Never read past the end of the buffer: missing high bits stay zero
        # and simply fail to match any valid VLC entry.
        for b in range(min(VLC_MAX_BITS, self.left())):
            pos = self.p + b
            if (self.d[pos >> 3] >> (pos & 7)) & 1:
                v |= 1 << b
        entry = VLC_TABLE[v]
        if entry is None or entry[1] > self.left():
            return -1
        sym, length = entry
        self.p += length
        return sym


def _decode_plane(gb, width, height, delta_table, reference, intra):
    """Decode one plane onto a fresh buffer.

    ``reference`` is the previous frame's plane (same dimensions) and is only
    consulted for first-row skips of inter frames.
    """
    dst = bytearray(width * height)
    for row in range(height):
        base = row * width
        predictor = 0
        x = 0
        while x < width:
            sym = gb.get_code()
            if sym <= 0:
                raise Iv2Error("truncated or invalid Indeo 2 bitstream")
            if sym >= 0x80:
                run = (sym - 0x7F) * 2
                if x + run > width:
                    raise Iv2Error("Indeo 2 skip run overruns row")
                if row == 0:
                    if intra:
                        # Nothing above to predict from and an intra frame has
                        # no reference: the freshly zeroed plane is left as
                        # is, so the run simply stays zero.
                        pass
                    else:
                        # Inter frame: continue the reference frame's pixels.
                        dst[base + x:base + x + run] = reference[base + x:base + x + run]
                else:
                    # Vertical prediction: repeat the pixels from the row above.
                    src = base - width + x
                    dst[base + x:base + x + run] = dst[src:src + run]
                x += run
            else:
                entry = sym * 2
                if entry + 1 >= len(delta_table):
                    raise Iv2Error("Indeo 2 delta index out of range")
                for offset in range(2):
                    if x >= width:
                        raise Iv2Error("Indeo 2 delta pair overruns row")
                    predictor = (predictor + delta_table[entry + offset]) & 0xFF
                    dst[base + x] = predictor
                    x += 1
        if x != width:
            raise Iv2Error("Indeo 2 row decoded to wrong width")
    return dst


def decode_frame(pkt, width, height, planes):
    if len(pkt) <= HEADER_SIZE:
        raise Iv2Error("Indeo 2 packet too small")
    intra = pkt[18] != 0
    ltab = pkt[0x22] & 3
    ctab = (pkt[0x22] >> 2) & 3
    if ctab > 3:
        raise Iv2Error("invalid chroma table index")
    gb = LeBits(pkt[HEADER_SIZE:])
    cw, ch = width >> 2, height >> 2

    # Decode into scratch buffers so a malformed packet can never leave the
    # persistent reference planes half updated.
    y_ref, u_ref, v_ref = planes
    y_new = _decode_plane(gb, width, height, IR2_DELTA_TABLES[ltab], y_ref, intra)
    u_new = _decode_plane(gb, cw, ch, IR2_DELTA_TABLES[ctab], u_ref, intra)
    v_new = _decode_plane(gb, cw, ch, IR2_DELTA_TABLES[ctab], v_ref, intra)

    planes[:] = [y_new, u_new, v_new]
    blob = bytes(y_new) + bytes(u_new) + bytes(v_new)
    return {
        "ok": True,
        "kind": "intra" if intra else "inter",
        "crc32": "%08x" % zlib.crc32(blob),
    }


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise Iv2Error("not an Indeo 2 stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if width < 8 or height < 8 or (width & 7) or (height & 3):
        raise Iv2Error("invalid Indeo 2 dimensions")
    planes = [
        bytearray(width * height),
        bytearray((width >> 2) * (height >> 2)),
        bytearray((width >> 2) * (height >> 2)),
    ]
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise Iv2Error("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if n > len(data) - pos:
            raise Iv2Error("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height, planes))
        except Iv2Error:
            frames.append({"ok": False, "kind": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
