"""XBIN (.xb): eXtended BINary text bitmap renderer.

An XBIN image consists of the 11-byte header ``"XBIN\\x1a"`` followed by the
column count, row count, font height and feature flags.  Optional sections
then appear in a fixed order:

* ``FLAG_PALETTE`` - sixteen RGB triplets of 6-bit VGA DAC values (48 bytes),
* ``FLAG_FONT``    - a 256-glyph bitmap font, ``256 * font_height`` bytes,
* ``FLAG_COMPRESS`` - the cell data is stored as XBIN compressed packets
  rather than raw (character, attribute) pairs.
"""
import struct
import zlib

from .font import CGA_FONT_8, CGA_PALETTE, VGA_FONT_16

MAGIC = b"XBIN"
HEADER_SIZE = 11
PALETTE_SIZE = 48
GLYPH_COUNT = 256
MAX_FONT_HEIGHT = 32

FLAG_PALETTE = 0x01
FLAG_FONT = 0x02
FLAG_COMPRESS = 0x04

# Packet types, stored in the top two bits of a compressed stream header byte.
# They are ordered by how much they compress: no compression, character-only,
# attribute-only, then both.
PACK_RAW = 0     # count complete (character, attribute) pairs
PACK_CHAR = 1    # one character followed by count attributes
PACK_ATTR = 2    # count characters followed by one attribute
PACK_BOTH = 3    # one (character, attribute) pair repeated count times


class XbinError(ValueError):
    pass


def _expand_component(value):
    """Scale one 6-bit VGA DAC component to 8 bits.

    XBIN stores palette components as 6-bit values (0-63); the standard
    conversion multiplies by four.  Out-of-range values are clamped so that a
    malformed palette cannot overflow past 255.
    """
    return min(value, 0x3F) * 4


def _parse_palette(data, pos):
    """Read the optional 6-bit VGA palette; returns (palette, new_pos)."""
    if pos + PALETTE_SIZE > len(data):
        raise XbinError("truncated XBIN palette")
    palette = []
    for index in range(16):
        offset = pos + index * 3
        red, green, blue = data[offset:offset + 3]
        palette.append((
            _expand_component(red),
            _expand_component(green),
            _expand_component(blue),
        ))
    return palette, pos + PALETTE_SIZE


def _parse_font(data, pos, font_height):
    """Read the optional custom bitmap font; returns (font, new_pos)."""
    size = GLYPH_COUNT * font_height
    if pos + size > len(data):
        raise XbinError("truncated XBIN font")
    return data[pos:pos + size], pos + size


def _builtin_font(font_height):
    """Pick the stock font to use when the file carries no custom bitmap.

    The XBIN spec only defines the built-in 8-pixel CGA and 16-pixel VGA
    fonts.  A file may still declare some other height without embedding a
    font (usually a converter bug); rather than fail, fall back to the 8-pixel
    CGA font, which is also what the previous native-only decoder did.
    """
    if font_height == 16:
        return VGA_FONT_16, 16
    return CGA_FONT_8, 8


def _unpack(data, pos, cell_count):
    """Expand an XBIN compressed stream into ``cell_count`` (char, attr) cells.

    Each packet starts with a control byte: the top two bits select the packet
    type and the low six bits give the run length minus one.  The four types
    are, from least to most compressed:

    * type 0 - ``count`` complete (character, attribute) pairs,
    * type 1 - one character followed by ``count`` attributes,
    * type 2 - ``count`` characters followed by one attribute,
    * type 3 - one (character, attribute) pair repeated ``count`` times.

    Decoding stops cleanly at the end of the stream.  A packet whose payload
    is cut short (for example alignment padding, or a writer that truncated the
    final run) is discarded whole, and any cells it would have described keep
    their blank default.  A complete packet that would overrun the
    ``cols * rows`` grid is clipped.
    """
    cells = bytearray(cell_count * 2)
    total = len(cells)
    end = len(data)
    index = 0

    while pos < end and index < total:
        header = data[pos]
        pos += 1
        kind = header >> 6
        count = (header & 0x3F) + 1

        if kind == PACK_RAW:
            size = count * 2
            if pos + size > end:
                break
            payload = data[pos:pos + size]
            pos += size
            pairs = zip(payload[0::2], payload[1::2])
        elif kind == PACK_CHAR:
            if pos + 1 + count > end:
                break
            char = data[pos]
            attrs = data[pos + 1:pos + 1 + count]
            pos += 1 + count
            pairs = ((char, attr) for attr in attrs)
        elif kind == PACK_ATTR:
            if pos + count + 1 > end:
                break
            chars = data[pos:pos + count]
            attr = data[pos + count]
            pos += count + 1
            pairs = ((char, attr) for char in chars)
        else:  # PACK_BOTH
            if pos + 2 > end:
                break
            char, attr = data[pos], data[pos + 1]
            pos += 2
            pairs = ((char, attr) for _ in range(count))

        for char, attr in pairs:
            if index >= total:
                break
            cells[index] = char
            cells[index + 1] = attr
            index += 2
    return cells


def _render(cells, cols, rows, font, font_height, palette):
    """Render (character, attribute) cells into a top-down RGB24 buffer."""
    width = cols * 8
    height = rows * font_height
    rgb = bytearray(width * height * 3)
    for row in range(rows):
        for col in range(cols):
            cell = (row * cols + col) * 2
            char = cells[cell]
            attr = cells[cell + 1]
            fg = palette[attr & 0x0F]
            bg = palette[(attr >> 4) & 0x0F]
            glyph = char * font_height
            for gy in range(font_height):
                bits = font[glyph + gy]
                offset = ((row * font_height + gy) * width + col * 8) * 3
                for gx in range(8):
                    color = fg if bits & (0x80 >> gx) else bg
                    rgb[offset] = color[0]
                    rgb[offset + 1] = color[1]
                    rgb[offset + 2] = color[2]
                    offset += 3
    return rgb


def parse(data):
    if len(data) < HEADER_SIZE or data[:5] != MAGIC:
        raise XbinError("not an XBIN image")
    cols, rows, font_height, flags = struct.unpack_from("<HHBB", data, 5)
    if cols == 0 or rows == 0:
        raise XbinError("invalid XBIN geometry")
    if font_height == 0 or font_height > MAX_FONT_HEIGHT:
        raise XbinError("invalid XBIN geometry")

    pos = HEADER_SIZE
    palette = CGA_PALETTE
    if flags & FLAG_PALETTE:
        palette, pos = _parse_palette(data, pos)

    if flags & FLAG_FONT:
        font, pos = _parse_font(data, pos, font_height)
        fh = font_height
    else:
        font, fh = _builtin_font(font_height)

    cell_count = cols * rows
    compressed = bool(flags & FLAG_COMPRESS)
    available = len(data) - pos
    if available < (1 if compressed else 2):
        raise XbinError("missing XBIN character data")

    if compressed:
        cells = _unpack(data, pos, cell_count)
    else:
        cells = bytearray(cell_count * 2)
        raw = data[pos:pos + cell_count * 2]
        cells[:len(raw)] = raw

    rgb = _render(cells, cols, rows, font, fh, palette)
    return {
        "cols": cols,
        "rows": rows,
        "font_height": fh,
        "width": cols * 8,
        "height": rows * fh,
        "compressed": compressed,
        "picture_crc32": "%08x" % zlib.crc32(rgb),
    }
