"""VBLE (.vble): lossless YUV420P video decoder."""
import struct
import zlib

MAGIC = b"VBLESEQ0"


class VbleError(ValueError):
    pass


MAX_LENGTH = 8


class BitReader:
    """Little-endian bit reader: bit 0 of each byte is read first."""

    __slots__ = ("data", "pos")

    def __init__(self, data):
        self.data = data
        self.pos = 0

    @property
    def bits_left(self):
        return len(self.data) * 8 - self.pos

    def read_bit(self):
        if self.pos >= len(self.data) * 8:
            raise VbleError("VBLE bitstream truncated")
        bit = (self.data[self.pos >> 3] >> (self.pos & 7)) & 1
        self.pos += 1
        return bit

    def read_bits(self, count):
        """Read ``count`` bits; the first bit read is the value's LSB."""
        value = 0
        for shift in range(count):
            value |= self.read_bit() << shift
        return value

    def read_length(self):
        """Read one unary-coded code length (0..8) in two stages.

        Stage one: N zero bits followed by a one bit encode length N
        for N in 0..7.  Eight zero bits are an escape prefix; stage two
        reads one more bit, which must be set, yielding length 8.
        Anything longer is invalid.
        """
        for count in range(MAX_LENGTH):
            if self.read_bit():
                return count
        if self.read_bit():
            return MAX_LENGTH
        raise VbleError("VBLE code length out of range")


def unpack_values(reader, total):
    """Two-phase unpack: read every unary code length first, then every
    value using its length."""
    lengths = [reader.read_length() for _ in range(total)]
    if reader.bits_left < sum(lengths):
        raise VbleError("VBLE packet too short")
    return [reader.read_bits(n) if n else 0 for n in lengths]


def zigzag(value):
    """Map a zigzag-coded unsigned value back to a signed residual."""
    return (value >> 1) ^ -(value & 1)


def median3(a, b, c):
    if c >= max(a, b):
        return min(a, b)
    if c <= min(a, b):
        return max(a, b)
    return a + b - c


def restore_plane(residuals, width, height):
    """Undo spatial prediction for one plane.

    The first row uses left prediction starting from 0.  Every later
    row uses median prediction over the left, top and top-left pixels;
    the prediction state is reset at the start of each row so that the
    first pixel of a row is predicted from the pixel directly above.
    """
    plane = bytearray(width * height)
    prev = None
    for y in range(height):
        row = residuals[y * width:(y + 1) * width]
        cur = bytearray(width)
        if y == 0:
            left = 0
            for x, res in enumerate(row):
                left = (left + res) & 0xFF
                cur[x] = left
        else:
            left = left_top = prev[0]
            for x, res in enumerate(row):
                pixel = (median3(left, prev[x], left_top) + res) & 0xFF
                cur[x] = pixel
                left_top = prev[x]
                left = pixel
        plane[y * width:(y + 1) * width] = cur
        prev = cur
    return plane


def decode_frame(pkt, width, height):
    if len(pkt) < 4:
        raise VbleError("VBLE packet too small")
    w_uv, h_uv = width // 2, height // 2
    total = width * height + 2 * w_uv * h_uv
    version = struct.unpack_from("<I", pkt, 0)[0]
    reader = BitReader(pkt[4:])
    values = unpack_values(reader, total)
    residuals = [zigzag(v) for v in values]
    planes = []
    offset = 0
    for pw, ph in ((width, height), (w_uv, h_uv), (w_uv, h_uv)):
        count = pw * ph
        planes.append(restore_plane(residuals[offset:offset + count], pw, ph))
        offset += count
    crc = zlib.crc32(b"".join(planes))
    return {"ok": True, "version": version, "crc32": "%08x" % crc}


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise VbleError("not a VBLE stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if width < 2 or height < 2 or (width & 1) or (height & 1):
        raise VbleError("invalid VBLE dimensions")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise VbleError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise VbleError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height))
        except VbleError:
            frames.append({"ok": False, "version": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
