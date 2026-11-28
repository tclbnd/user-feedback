"""SNES Mode 7 snapshots (.m7): render the 256 x 224 BG1 frame and summarise it."""
import struct
import zlib

W, H = 256, 224


class M7Error(ValueError):
    pass


def _s(v, bits):
    v &= (1 << bits) - 1
    return (v - (1 << bits)) if v >> (bits - 1) else v


def render(sel, a, b, c, d, cx, cy, hofs, vofs, vram):
    # M7A..M7D are signed 8.8 fixed-point matrix coefficients.
    a, b, c, d = (_s(t, 16) for t in (a, b, c, d))
    # M7X/M7Y and M7HOFS/M7VOFS are 13-bit signed scroll/center values.
    cx, cy, hofs, vofs = (_s(t, 13) for t in (cx, cy, hofs, vofs))
    # M7SEL: bit0 = horizontal flip, bit1 = vertical flip,
    # bits7-6 = screen-over / outside-map mode.
    over, hflip, vflip = sel >> 6 & 3, sel & 1, sel >> 1 & 1

    def rd(i):
        # VRAM past the given length reads as 0; never wrap negative indexes.
        return vram[i] if 0 <= i < len(vram) else 0

    # The scroll-center subtraction wraps in 11-bit hardware arithmetic.
    hc = (hofs - cx) & 0x7FF
    vc = (vofs - cy) & 0x7FF
    out = bytearray(W * H)
    for line in range(H):
        # Flipping reverses the hardware scan counter: 256 columns, 224 lines.
        y = 223 - line if vflip else line
        ox = a * hc + b * vc + b * y + (cx << 8)
        oy = c * hc + d * vc + d * y + (cy << 8)
        for sx in range(W):
            x = 255 - sx if hflip else sx
            px, py = (ox + a * x) >> 8, (oy + c * x) >> 8
            # The Mode 7 map is 1024 x 1024 pixels (128 x 128 tiles).
            oob = bool((px | py) & ~0x3FF)
            if over == 2 and oob:
                # Outside the map: background is transparent (palette 0).
                pal = 0
                out[line * W + sx] = pal
                continue
            if over == 3 and oob:
                # Outside the map: tile #0 is forced.
                tile = 0
            else:
                # Tilemap is word addresses 0..0x3FFF, tile number in the
                # low byte of each word (byte-address order VRAM).
                map_word = (py >> 3 & 0x7F) * 0x80 + (px >> 3 & 0x7F)
                tile = rd(map_word << 1)
            # Tile data starts at word address 0x4000 (byte 0x8000); each
            # 8bpp tile is 32 words in two 16-word planes (even and odd
            # pixel columns), two words per row per plane.
            tile_word = (0x4000 + (tile << 5)
                         + ((py & 7) << 1) + (px >> 2 & 1)
                         + ((px & 1) << 4))
            pal = rd(tile_word << 1)
            out[line * W + sx] = pal
    return bytes(out)


def parse(data):
    if len(data) < 8 or data[:8] != b"SNESM7\0\0":
        raise M7Error("not a Mode 7 snapshot")
    if len(data) < 8 + 17 + 4:
        raise M7Error("register block is truncated")
    sel, a, b, c, d, cx, cy, h, v = struct.unpack_from("<B4H4H", data, 8)
    n = struct.unpack_from("<I", data, 25)[0]
    ram = data[29:29 + n]
    if len(ram) < n:
        raise M7Error("VRAM is truncated")
    img = render(sel, a, b, c, d, cx, cy, h, v, ram)
    hist = {}
    for p in img:
        if p:
            hist[p] = hist.get(p, 0) + 1
    at = lambda x, y: img[y * W + x]
    return {"screen_over": ("wrap", "wrap", "transparent", "tile0")[sel >> 6 & 3], "hflip": bool(sel & 1), "vflip": bool(sel & 2),
            "matrix": ["%.4f" % (_s(t, 16) / 256) for t in (a, b, c, d)], "center": [_s(cx, 13), _s(cy, 13)],
            "scroll": [_s(h, 13), _s(v, 13)], "opaque": sum(hist.values()),
            "histogram": {str(k): hist[k] for k in sorted(hist)},
            "samples": [at(0, 0), at(255, 0), at(0, 223), at(255, 223), at(128, 112), at(37, 191), at(200, 50)],
            "crc32": "%08x" % zlib.crc32(img)}
