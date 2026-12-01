"""IBM Ultimotion (.ulti): OS/2 YUV410P block video decoder."""
import struct
import zlib

from .codebook import ULTI_CODEBOOK

MAGIC = b"ULTISEQ0"

BLOCK_COORDS = (0, 0, 4, 0, 0, 4, 4, 4)
ANGLE_BY_INDEX = (0, 2, 6, 12)
ULTI_LUMAS = (
    0x10, 0x13, 0x17, 0x1A, 0x1E, 0x21, 0x25, 0x28,
    0x2C, 0x2F, 0x33, 0x36, 0x3A, 0x3D, 0x41, 0x44,
    0x48, 0x4B, 0x4F, 0x52, 0x56, 0x59, 0x5C, 0x60,
    0x63, 0x67, 0x6A, 0x6E, 0x71, 0x75, 0x78, 0x7C,
    0x7F, 0x83, 0x86, 0x8A, 0x8D, 0x91, 0x94, 0x98,
    0x9B, 0x9F, 0xA2, 0xA5, 0xA9, 0xAC, 0xB0, 0xB3,
    0xB7, 0xBA, 0xBE, 0xC1, 0xC5, 0xC8, 0xCC, 0xCF,
    0xD3, 0xD6, 0xDA, 0xDD, 0xE1, 0xE4, 0xE8, 0xEB,
)
ULTI_CHROMAS = (
    0x60, 0x67, 0x6D, 0x73, 0x7A, 0x80, 0x86, 0x8D,
    0x93, 0x99, 0xA0, 0xA6, 0xAC, 0xB3, 0xB9, 0xC0,
)

GRAD_PATTERNS = (
    (0, 1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3),
    (1, 2, 3, 3, 0, 1, 2, 3, 0, 1, 2, 3, 0, 0, 1, 2),
    (1, 2, 3, 3, 1, 2, 2, 3, 0, 1, 1, 2, 0, 0, 1, 2),
    (2, 3, 3, 3, 1, 2, 2, 3, 0, 1, 1, 2, 0, 0, 0, 1),
    (3, 3, 3, 3, 2, 2, 2, 2, 1, 1, 1, 1, 0, 0, 0, 0),
    (3, 3, 3, 2, 3, 2, 2, 1, 2, 1, 1, 0, 1, 0, 0, 0),
    (3, 3, 2, 2, 3, 2, 1, 1, 2, 2, 1, 0, 1, 1, 0, 0),
    (3, 3, 2, 1, 3, 2, 1, 0, 3, 2, 1, 0, 2, 1, 0, 0),
)
QUAD_PATTERN = (0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 3, 3, 2, 2, 3, 3)


class UltiError(ValueError):
    pass


def _put_yuv(planes, width, x, y, luma, chroma):
    yp, p1, p2 = planes
    cw = width // 4
    cidx = (y // 4) * cw + (x // 4)
    # A chroma byte packs the two 4-bit chroma indices in stream order:
    # the high nibble is the first chroma plane (U / Cb, plane 1) and the
    # low nibble is the second plane (V / Cr, plane 2).  The decoder used
    # to assign the nibbles the other way round, swapping the two colour
    # planes of every block.
    p1[cidx] = ULTI_CHROMAS[(chroma >> 4) & 0xF]
    p2[cidx] = ULTI_CHROMAS[chroma & 0xF]
    for i in range(16):
        yp[(y + (i >> 2)) * width + x + (i & 3)] = ULTI_LUMAS[luma[i] & 0x3F]


def _put_grad(planes, width, x, y, y4, chroma, angle):
    yv = list(y4)
    angle &= 7
    # The stream's angle numbering runs opposite to the row order of
    # GRAD_PATTERNS (angle 0 selects the horizontal layout that the
    # table stores last in the rotated sequence), so reflect the index.
    pat = GRAD_PATTERNS[7 - angle]
    luma = [yv[idx] for idx in pat]
    _put_yuv(planes, width, x, y, luma, chroma)


def _put_pattern(planes, width, x, y, f0, f1, y0, y1, chroma):
    luma = [0] * 16
    # Each mask byte supplies eight bits of the 4x4 bitmap, read in the
    # same big-endian / MSB-first order as every other packed field: bit
    # 7 is the first pixel of the group.  (Mask bytes that are
    # bit-symmetric are unaffected, which is why the demo fixtures hid
    # the swapped bit order.)
    for i in range(8):
        luma[i] = y1 if (f0 & (0x80 >> i)) else y0
    for i in range(8):
        luma[8 + i] = y1 if (f1 & (0x80 >> i)) else y0
    _put_yuv(planes, width, x, y, luma, chroma)


def decode_frame(pkt, width, height, planes):
    total_blocks = (width // 8) * (height // 8)
    n = len(pkt)
    pos = 0

    def get_u8():
        nonlocal pos
        if pos >= n:
            return 0
        b = pkt[pos]
        pos += 1
        return b

    def get_be16():
        return (get_u8() << 8) | get_u8()

    def get_be24():
        return (get_u8() << 16) | (get_u8() << 8) | get_u8()

    modifier = 0
    uniq = 0
    mode = 0
    blocks = 0
    done = False
    x = 0
    y = 0

    while not done:
        if blocks >= total_blocks or y >= height:
            break
        if pos >= n:
            raise UltiError("insufficient data in ULTI frame")
        idx = pkt[pos]
        pos += 1
        if (idx & 0xF8) == 0x70:
            if idx == 0x70:
                modifier = get_u8()
            elif idx == 0x71:
                uniq = 1
            elif idx == 0x72:
                mode = 0 if mode else 1
            elif idx == 0x73:
                done = True
            elif idx == 0x74:
                skip = get_u8()
                blocks += skip
                x += skip * 8
                while x >= width:
                    x -= width
                    y += 8
        else:
            if mode or uniq:
                cf = 1
                chroma = 0
            else:
                cf = 0
                chroma = get_u8() if idx else 0
            for i in range(4):
                code = (idx >> (6 - i * 2)) & 3
                if not code:
                    continue
                if cf:
                    chroma = get_u8()
                tx = x + BLOCK_COORDS[i * 2]
                ty = y + BLOCK_COORDS[i * 2 + 1]
                if code == 1:
                    tmp = get_u8()
                    angle = ANGLE_BY_INDEX[(tmp >> 6) & 3]
                    y0 = tmp & 0x3F
                    y4 = [y0, y0, y0, y0]
                    _put_grad(planes, width, tx, ty, y4, chroma, angle)
                elif code == 2:
                    if modifier:
                        tmp = get_be24()
                        y4 = [(tmp >> 18) & 0x3F, (tmp >> 12) & 0x3F, (tmp >> 6) & 0x3F, tmp & 0x3F]
                        angle = 16
                    else:
                        tmp = get_be16()
                        angle = (tmp >> 12) & 0xF
                        base = (tmp & 0xFFF) << 2
                        y4 = [ULTI_CODEBOOK[base], ULTI_CODEBOOK[base + 1],
                              ULTI_CODEBOOK[base + 2], ULTI_CODEBOOK[base + 3]]
                    _put_grad(planes, width, tx, ty, y4, chroma, angle)
                else:
                    if modifier:
                        if pos + 12 > n:
                            raise UltiError("insufficient data for raw 4x4 block")
                        luma = []
                        for _ in range(4):
                            tmp = (pkt[pos] << 16) | (pkt[pos + 1] << 8) | pkt[pos + 2]
                            pos += 3
                            luma.extend([(tmp >> 18) & 0x3F, (tmp >> 12) & 0x3F,
                                         (tmp >> 6) & 0x3F, tmp & 0x3F])
                        _put_yuv(planes, width, tx, ty, luma, chroma)
                    else:
                        if pos + 4 > n:
                            raise UltiError("insufficient data for mode3 block")
                        b0, b1, b2, b3 = pkt[pos:pos + 4]
                        pos += 4
                        if b0 & 0x80:
                            angle = (b0 >> 4) & 7
                            tmp = (b0 << 8) | b1
                            y4 = [(tmp >> 6) & 0x3F, tmp & 0x3F, b2 & 0x3F, b3 & 0x3F]
                            _put_grad(planes, width, tx, ty, y4, chroma, angle)
                        else:
                            _put_pattern(planes, width, tx, ty, b0, b1, b2 & 0x3F, b3 & 0x3F, chroma)
            # 0x71 is a one-shot "independent chroma for this 8x8
            # superblock" marker: its per-4x4-subblock chroma bytes only
            # apply to the header just decoded.  Leaving `uniq` latched
            # made every later superblock consume an extra chroma byte per
            # sub-block and desynchronised the whole packet stream.
            uniq = 0
            blocks += 1
            x += 8
            if x >= width:
                x = 0
                y += 8

    blob = bytes(planes[0]) + bytes(planes[1]) + bytes(planes[2])
    return {"ok": True, "crc32": "%08x" % zlib.crc32(blob)}


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise UltiError("not an Ultimotion stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if width < 8 or height < 8 or (width & 7) or (height & 7):
        raise UltiError("invalid Ultimotion dimensions")
    planes = [
        bytearray(width * height),
        bytearray((width // 4) * (height // 4)),
        bytearray((width // 4) * (height // 4)),
    ]
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise UltiError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise UltiError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height, planes))
        except UltiError:
            frames.append({"ok": False, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
