"""Dr. Halo CUT + PAL indexed RLE raster image decoder."""
import struct
import zlib

MAGIC = b"HALO"

PAL_MAGIC = b"AH"
PAL_HEADER_LEN = 40
PAL_PAGE = 512
PAL_ENTRY_LEN = 6  # three little-endian u16 channels (R, G, B)


class HaloError(ValueError):
    pass


def _decode_cut_row(line: bytes, width: int) -> bytes:
    """Decode one CUT RLE scanline.

    Control byte ``0x00`` terminates the line.  A control byte with the
    high bit set encodes a run of ``ctrl & 0x7F`` copies of the following
    byte; otherwise the low 7 bits count literal bytes that follow.
    The decoded row must be exactly ``width`` pixels wide.
    """
    out = bytearray()
    pos = 0
    size = len(line)
    while pos < size:
        ctrl = line[pos]
        pos += 1
        if ctrl == 0x00:
            break  # end-of-line terminator
        if ctrl & 0x80:
            run = ctrl & 0x7F
            if pos >= size:
                raise HaloError("truncated run packet in CUT line")
            value = line[pos]
            pos += 1
            if len(out) + run > width:
                raise HaloError("CUT line overflows declared width")
            out.extend([value] * run)
        else:
            if pos + ctrl > size:
                raise HaloError("truncated literal packet in CUT line")
            if len(out) + ctrl > width:
                raise HaloError("CUT line overflows declared width")
            out.extend(line[pos : pos + ctrl])
            pos += ctrl
    if len(out) != width:
        raise HaloError(
            "CUT line decodes to %d pixels, expected %d" % (len(out), width)
        )
    return bytes(out)


def _scale_channel(value: int, maximum: int) -> int:
    """Normalize a channel value in ``0..maximum`` to 8-bit ``0..255``."""
    return (value * 255 + maximum // 2) // maximum


def _decode_pal(pal: bytes):
    """Decode a Dr. Halo .pal block into a list of 8-bit ``(R, G, B)`` tuples.

    Layout: a 40-byte header (``AH`` magic, version, declared file size,
    file type, reserved, max color index, per-channel maxima, 20-byte
    name) followed by ``max_index + 1`` palette entries of three
    little-endian u16 channels.  Entries are packed into 512-byte pages
    (counted from the start of the .pal block) and never straddle a page
    boundary; the slack at the end of a page is skipped.
    """
    if len(pal) < PAL_HEADER_LEN:
        raise HaloError("truncated PAL header")
    if pal[:2] != PAL_MAGIC:
        raise HaloError("bad PAL magic")
    _version, declared_size, _ftype = struct.unpack_from("<HHH", pal, 2)
    if declared_size != len(pal):
        raise HaloError("PAL declared size does not match block length")
    max_index, max_r, max_g, max_b = struct.unpack_from("<HHHH", pal, 12)
    if max_r == 0 or max_g == 0 or max_b == 0:
        raise HaloError("PAL channel maximum is zero")
    colors = max_index + 1
    palette = []
    pos = PAL_HEADER_LEN
    while len(palette) < colors:
        page_end = (pos // PAL_PAGE + 1) * PAL_PAGE
        if pos + PAL_ENTRY_LEN > page_end:
            pos = page_end  # align to the next 512-byte page
            continue
        if pos + PAL_ENTRY_LEN > len(pal):
            raise HaloError("truncated PAL palette data")
        r, g, b = struct.unpack_from("<HHH", pal, pos)
        pos += PAL_ENTRY_LEN
        if r > max_r or g > max_g or b > max_b:
            raise HaloError("PAL channel value exceeds declared maximum")
        palette.append(
            (
                _scale_channel(r, max_r),
                _scale_channel(g, max_g),
                _scale_channel(b, max_b),
            )
        )
    return palette


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise HaloError("HALO container must be bytes")
    data = bytes(data)
    if len(data) < 12:
        raise HaloError("truncated HALO container")
    if data[:4] != MAGIC:
        raise HaloError("bad HALO magic")
    cut_len = struct.unpack_from("<I", data, 4)[0]
    if 8 + cut_len + 4 > len(data):
        raise HaloError("truncated HALO container")
    cut = data[8 : 8 + cut_len]
    pal_len = struct.unpack_from("<I", data, 8 + cut_len)[0]
    if 8 + cut_len + 4 + pal_len > len(data):
        raise HaloError("truncated HALO container")
    pal = data[8 + cut_len + 4 : 8 + cut_len + 4 + pal_len]

    if pal_len:
        palette = _decode_pal(pal)
    else:
        palette = [(i, i, i) for i in range(256)]  # identity grayscale

    if len(cut) < 6:
        raise HaloError("truncated CUT header")
    width, height, _reserved = struct.unpack_from("<HHH", cut, 0)
    if width == 0 or height == 0:
        raise HaloError("bad CUT dimensions")
    pos = 6
    rgb = bytearray(width * height * 3)
    for y in range(height):
        if pos + 2 > len(cut):
            raise HaloError("truncated CUT line")
        line_bytes = struct.unpack_from("<H", cut, pos)[0]
        pos += 2
        if pos + line_bytes > len(cut):
            raise HaloError("truncated CUT line")
        row = _decode_cut_row(cut[pos : pos + line_bytes], width)
        pos += line_bytes
        for x, idx in enumerate(row):
            if idx >= len(palette):
                raise HaloError("CUT pixel index out of palette range")
            r, g, b = palette[idx]
            off = (y * width + x) * 3
            rgb[off] = r
            rgb[off + 1] = g
            rgb[off + 2] = b
    return {
        "width": width,
        "height": height,
        "has_palette": pal_len > 0,
        "pixels": width * height,
        "first_row": [list(rgb[i * 3 : i * 3 + 3]) for i in range(min(width, 8))],
        "picture_crc32": f"{zlib.crc32(bytes(rgb)) & 0xFFFFFFFF:08x}",
    }
