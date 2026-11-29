"""X-Face (.xface): 48x48 monochrome Usenet/mail avatar decoder."""
import zlib

from .tables import G_TABLES, PROBRANGES_2X2, PROBRANGES_PER_LEVEL

WIDTH = 48
HEIGHT = 48
PIXELS = WIDTH * HEIGHT
FIRST_PRINT = 0x21
LAST_PRINT = 0x7E
PRINTS = LAST_PRINT - FIRST_PRINT + 1
MAX_DIGITS = 666

COLOR_BLACK = 0
COLOR_GREY = 1
COLOR_WHITE = 2


class XfaceError(ValueError):
    pass


def _pop_integer(b_box, pranges):
    r = b_box[0] & 0xFF
    b_box[0] >>= 8
    for i, (rng, off) in enumerate(pranges):
        if off <= r < off + rng:
            b_box[0] = b_box[0] * rng + (r - off)
            return i
    raise XfaceError("probability range lookup failed")


def _pop_greys(b_box, bmp, ox, oy, w, h):
    if w > 3:
        hw = w // 2
        hh = h // 2
        _pop_greys(b_box, bmp, ox, oy, hw, hh)
        _pop_greys(b_box, bmp, ox + hw, oy, hw, hh)
        _pop_greys(b_box, bmp, ox, oy + hh, hw, hh)
        _pop_greys(b_box, bmp, ox + hw, oy + hh, hw, hh)
    else:
        v = _pop_integer(b_box, PROBRANGES_2X2)
        base = oy * WIDTH + ox
        if v & 8:
            bmp[base] = 1
        if v & 4:
            bmp[base + 1] = 1
        if v & 2:
            bmp[base + WIDTH] = 1
        if v & 1:
            bmp[base + WIDTH + 1] = 1


def _decode_block(b_box, bmp, ox, oy, w, h, level):
    c = _pop_integer(b_box, PROBRANGES_PER_LEVEL[level])
    if c == COLOR_WHITE:
        return
    if c == COLOR_BLACK:
        _pop_greys(b_box, bmp, ox, oy, w, h)
        return
    hw = w // 2
    hh = h // 2
    nl = level + 1
    _decode_block(b_box, bmp, ox, oy, hw, hh, nl)
    _decode_block(b_box, bmp, ox + hw, oy, hw, hh, nl)
    _decode_block(b_box, bmp, ox, oy + hh, hw, hh, nl)
    _decode_block(b_box, bmp, ox + hw, oy + hh, hw, hh, nl)


def _generate_face(bmp):
    g00, g01, g02 = G_TABLES["g_00"], G_TABLES["g_01"], G_TABLES["g_02"]
    g10, g11, g12 = G_TABLES["g_10"], G_TABLES["g_11"], G_TABLES["g_12"]
    g20, g21, g22 = G_TABLES["g_20"], G_TABLES["g_21"], G_TABLES["g_22"]
    g30, g31, g32 = G_TABLES["g_30"], G_TABLES["g_31"], G_TABLES["g_32"]
    g40, g41, g42 = G_TABLES["g_40"], G_TABLES["g_41"], G_TABLES["g_42"]
    src = bytes(bmp)
    for j in range(HEIGHT):
        for i in range(WIDTH):
            h = i + j * WIDTH
            k = 0
            for m in range(j - 2, j + 1):
                for l in range(i - 2, i + 3):
                    if m < 0 or l < 0 or l >= WIDTH or (m == j and l >= i):
                        continue
                    k = (k << 1) + src[l + m * WIDTH]
            if i == 0:
                tbl = g22 if j == 0 else (g21 if j == 1 else g20)
            elif i == 1:
                tbl = g12 if j == 0 else (g11 if j == 1 else g10)
            elif i == WIDTH - 2:
                tbl = g42 if j == 0 else (g41 if j == 1 else g40)
            elif i == WIDTH - 1:
                tbl = g32 if j == 0 else (g31 if j == 1 else g30)
            else:
                tbl = g02 if j == 0 else (g01 if j == 1 else g00)
            bmp[h] ^= (tbl[k >> 3] >> (7 - (k & 7))) & 1


def parse(data):
    if not data:
        raise XfaceError("empty X-Face input")
    b = 0
    digits = 0
    for ch in data:
        if ch < FIRST_PRINT or ch > LAST_PRINT:
            raise XfaceError("unexpected non-printable byte in X-Face")
        digits += 1
        b = b * PRINTS + (ch - FIRST_PRINT)
    if digits == 0:
        raise XfaceError("no printable X-Face digits")

    b_box = [b]
    bmp = bytearray(PIXELS)
    for oy in (0, 16, 32):
        for ox in (0, 16, 32):
            _decode_block(b_box, bmp, ox, oy, 16, 16, 0)

    _generate_face(bmp)

    packed = bytearray(PIXELS // 8)
    for idx in range(0, PIXELS, 8):
        byte = 0
        for bit in range(8):
            byte = (byte << 1) | bmp[idx + bit]
        packed[idx // 8] = byte
    black = sum(bmp)
    return {
        "width": WIDTH,
        "height": HEIGHT,
        "digits": digits,
        "black": black,
        "white": PIXELS - black,
        "picture_crc32": "%08x" % zlib.crc32(packed),
    }
