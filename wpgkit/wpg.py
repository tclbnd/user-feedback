"""WordPerfect Graphics (WPG1) bitmap and RLE decoder.

WPG1 file layout::

    file header (16 bytes)
      uint32 magic   = b"\xffWPC"
      uint32 offset  first record position (typically 16)
      uint8  product type
      uint8  file version
      uint8  file type / security (0x01 = normal graphics)
      uint8  encryption flag (0 == unencrypted)
      uint32 reserved
    record stream
      uint8  record type
      size   1 / 3 / 5 byte variable-length encoding
      body   size bytes
    End WPG record (0x10, empty body)

Raster data inside Bitmap Type 1 (0x0B) / Type 2 (0x14) records is packed
with the WPG four-branch RLE:

* 0x01..0x7F  literal copy of the next N bytes
* 0x81..0xFF  repeat the next byte (N & 0x7F) times
* 0x00 <N>    N zero (black) bytes
* 0x80 <N>    repeat the previous scanline N times
              (zero-filled before the first scanline)
"""
import zlib

from .tables import DEFAULT_WPG_PALETTE

MAGIC = b"\xffWPC"
HEADER_SIZE = 16
PALETTE_SIZE = 256

RECORD_COLOR_MAP = 0x0E
RECORD_BITMAP_1 = 0x0B
RECORD_BITMAP_2 = 0x14
RECORD_END_WPG = 0x10

SIZE_ESCAPE = 0xFF
SIZE_WORD_FOLLOWS = 0x0000

SUPPORTED_BPP = (1, 2, 4, 8)

# Bitmap Type 1 header: five little-endian uint16 fields.
BITMAP1_HEADER_SIZE = 10
# Bitmap Type 2 header: six reserved bytes + seven uint16 fields.
BITMAP2_HEADER_SIZE = 20


class WpgError(ValueError):
    """Raised when a WPG1 stream is malformed or unsupported."""


def _u16(buf, offset):
    return int.from_bytes(buf[offset:offset + 2], "little")


def _read_record_size(data, pos):
    """Parse the 1/3/5-byte variable record size; return (size, new_pos)."""
    end = len(data)
    if pos + 1 > end:
        raise WpgError("truncated record size")
    marker = data[pos]
    pos += 1
    if marker != SIZE_ESCAPE:
        # 1-byte form: the size itself.
        return marker, pos
    if pos + 2 > end:
        raise WpgError("truncated extended record size")
    word = int.from_bytes(data[pos:pos + 2], "little")
    pos += 2
    if word != SIZE_WORD_FOLLOWS:
        # 3-byte form: 0xFF followed by a uint16 size.
        return word, pos
    # 5-byte form: 0xFF 0x0000 followed by a uint32 size.
    if pos + 4 > end:
        raise WpgError("truncated 4-byte record size")
    size = int.from_bytes(data[pos:pos + 4], "little")
    return size, pos + 4


def _iter_records(data, start):
    """Yield (record_type, body_bytes) for every record in the stream."""
    pos = start
    end = len(data)
    while pos < end:
        if pos + 1 > end:
            raise WpgError("truncated record header")
        record_type = data[pos]
        size, body_pos = _read_record_size(data, pos + 1)
        body_end = body_pos + size
        if body_end > end:
            raise WpgError("record body exceeds file size")
        yield record_type, data[body_pos:body_end]
        pos = body_end
        if record_type == RECORD_END_WPG:
            return


def _apply_color_map(body, palette):
    """Apply a Color Map (0x0E) record as a local palette override."""
    if len(body) < 4:
        raise WpgError("truncated Color Map record")
    start_index = _u16(body, 0)
    count = _u16(body, 2)
    entries = body[4:]
    if count * 3 != len(entries):
        raise WpgError("malformed Color Map record")
    if start_index + count > PALETTE_SIZE:
        raise WpgError("Color Map index out of range")
    for i in range(count):
        base = 3 * i
        palette[start_index + i] = (
            entries[base], entries[base + 1], entries[base + 2])


def _decode_rle(stream, row_size, total):
    """Decompress WPG RLE into exactly total packed bitmap bytes."""
    out = bytearray()
    i = 0
    n = len(stream)
    zero_row = b"\x00" * row_size

    while len(out) < total:
        if i >= n:
            raise WpgError("truncated RLE stream")
        code = stream[i]
        i += 1

        if code == 0x80:
            # Repeat the previous scanline (block copy of row_size bytes).
            if i >= n:
                raise WpgError("truncated RLE scanline repeat count")
            count = stream[i]
            i += 1
            for _ in range(count):
                if len(out) >= row_size:
                    out.extend(out[-row_size:])
                else:
                    # No previous scanline yet: emit a zero scanline.
                    out.extend(zero_row)
        elif code == 0x00:
            # Zero (black) run.
            if i >= n:
                raise WpgError("truncated RLE zero-run count")
            count = stream[i]
            i += 1
            out.extend(b"\x00" * count)
        elif code & 0x80:
            # 0x81..0xFF: repeat the next byte (code & 0x7F) times.
            if i >= n:
                raise WpgError("truncated RLE byte-repeat value")
            value = stream[i]
            i += 1
            out.extend(bytes([value]) * (code & 0x7F))
        else:
            # 0x01..0x7F: literal copy.
            count = code
            if i + count > n:
                raise WpgError("truncated RLE literal run")
            out.extend(stream[i:i + count])
            i += count

        if len(out) > total:
            raise WpgError("RLE output exceeds bitmap dimensions")
    return bytes(out), i


def _unpack_pixels(raw, width, height, bpp):
    """Expand packed 1/2/4/8-bit indices, MSB-first inside each byte."""
    row_size = (width * bpp + 7) // 8
    mask = (1 << bpp) - 1
    pixels_per_byte = 8 // bpp
    indices = [0] * (width * height)
    out_pos = 0
    for y in range(height):
        row = raw[y * row_size:(y + 1) * row_size]
        x = 0
        for byte in row:
            for slot in range(pixels_per_byte):
                shift = 8 - bpp * (slot + 1)
                indices[out_pos] = (byte >> shift) & mask
                out_pos += 1
                x += 1
                if x == width:
                    break
            if x == width:
                break
    return indices


def _decode_bitmap(record_type, body, palette):
    """Parse a Bitmap Type 1/2 record header, RLE and packed pixels."""
    if record_type == RECORD_BITMAP_1:
        if len(body) < BITMAP1_HEADER_SIZE:
            raise WpgError("truncated Bitmap Type 1 header")
        width = _u16(body, 0)
        height = _u16(body, 2)
        bpp = _u16(body, 4)
        # body[6:8] horizontal, body[8:10] vertical resolution (DPI).
        rle_start = BITMAP1_HEADER_SIZE
    else:
        if len(body) < BITMAP2_HEADER_SIZE:
            raise WpgError("truncated Bitmap Type 2 header")
        # body[0:6] reserved (three unused uint16 fields).
        width = _u16(body, 6)
        height = _u16(body, 8)
        bpp = _u16(body, 14)
        # body[16:18] horizontal, body[18:20] vertical resolution.
        rle_start = BITMAP2_HEADER_SIZE

    if width == 0 or height == 0:
        raise WpgError("bitmap dimensions must be non-zero")
    if bpp not in SUPPORTED_BPP:
        raise WpgError("unsupported bit depth: %d" % bpp)

    row_size = (width * bpp + 7) // 8
    total = row_size * height
    packed, _ = _decode_rle(body[rle_start:], row_size, total)
    indices = _unpack_pixels(packed, width, height, bpp)

    rgb = bytearray(width * height * 3)
    for i, index in enumerate(indices):
        r, g, b = palette[index]
        base = 3 * i
        rgb[base] = r
        rgb[base + 1] = g
        rgb[base + 2] = b

    first_row = [list(palette[indices[x]]) for x in range(min(8, width))]
    return {
        "width": width,
        "height": height,
        "bpp": bpp,
        "record_type": record_type,
        "pixels": width * height,
        "first_row": first_row,
        "rgb24": bytes(rgb),
    }


def parse(data: bytes) -> dict:
    """Parse a WPG1 byte string and summarise the first embedded bitmap."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE:
        raise WpgError("truncated WPG header")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise WpgError("bad WPG magic")

    start = int.from_bytes(data[4:8], "little")
    # Byte 8 product type, byte 9 file version; byte 11 is the
    # encryption flag (0 == unencrypted, anything else is encrypted).
    encrypted = data[11]
    if encrypted != 0:
        raise WpgError("encrypted WPG files are not supported")
    if start < HEADER_SIZE or start > len(data):
        raise WpgError("invalid WPG record offset")

    palette = list(DEFAULT_WPG_PALETTE)
    records = 0
    bitmap = None
    for record_type, body in _iter_records(data, start):
        records += 1
        if record_type == RECORD_COLOR_MAP:
            _apply_color_map(body, palette)
        elif record_type in (RECORD_BITMAP_1, RECORD_BITMAP_2) and bitmap is None:
            bitmap = _decode_bitmap(record_type, body, palette)
        # Every other record type (window attributes, lines, text, ...)
        # carries no raster data and is skipped.

    if bitmap is None:
        raise WpgError("no bitmap record found")

    rgb24 = bitmap["rgb24"]
    return {
        "width": bitmap["width"],
        "height": bitmap["height"],
        "bpp": bitmap["bpp"],
        "record_type": bitmap["record_type"],
        "records": records,
        "pixels": bitmap["pixels"],
        "first_row": bitmap["first_row"],
        "picture_crc32": "%08x" % (zlib.crc32(rgb24) & 0xFFFFFFFF),
    }
