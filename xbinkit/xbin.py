"""XBIN (.xb): eXtended BINary text bitmap renderer."""
import struct
import zlib

from .font import CGA_FONT_8, CGA_PALETTE, VGA_FONT_16

MAGIC = b"XBIN"
FLAG_PALETTE = 0x01
FLAG_FONT = 0x02
FLAG_COMPRESS = 0x04


class XbinError(ValueError):
    pass


def parse(data):
    if len(data) < 11 or data[:5] != MAGIC:
        raise XbinError("not an XBIN image")
    cols, rows, font_height, flags = struct.unpack_from("<HHBB", data, 5)
    if cols == 0 or rows == 0 or font_height == 0 or font_height > 32:
        raise XbinError("invalid XBIN geometry")
    if flags & (FLAG_PALETTE | FLAG_FONT | FLAG_COMPRESS):
        raise XbinError("custom palette, custom font, and compression are not supported")

    font = VGA_FONT_16 if font_height == 16 else CGA_FONT_8
    fh = 16 if font_height == 16 else 8
    width = cols * 8
    height = rows * fh
    rgb = bytearray(width * height * 3)
    pos = 11
    n = len(data)
    for r in range(rows):
        for c in range(cols):
            if pos + 1 >= n:
                break
            ch, attr = data[pos], data[pos + 1]
            pos += 2
            fg = CGA_PALETTE[attr & 0x0F]
            bg = CGA_PALETTE[(attr >> 4) & 0x0F]
            goff = ch * fh
            for gy in range(fh):
                bits = font[goff + gy]
                for gx in range(8):
                    color = fg if (bits & (0x80 >> gx)) else bg
                    o = ((r * fh + gy) * width + c * 8 + gx) * 3
                    rgb[o], rgb[o + 1], rgb[o + 2] = color
    return {
        "cols": cols,
        "rows": rows,
        "font_height": fh,
        "width": width,
        "height": height,
        "compressed": False,
        "picture_crc32": "%08x" % zlib.crc32(rgb),
    }
