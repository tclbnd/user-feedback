"""Dr. Halo CUT + PAL indexed RLE raster image decoder."""
import struct
import zlib

MAGIC = b"HALO"


class HaloError(ValueError):
    pass


def _decode_cut_row_basic(line_buf: bytes, width: int) -> bytes:
    out = bytearray()
    pos = 0
    while pos < len(line_buf) and len(out) < width:
        ctrl = line_buf[pos]
        pos += 1
        if ctrl == 0:
            break
        if ctrl & 0x80:
            run = (ctrl & 0x7F) + 1
            out.extend([line_buf[pos]] * run)
            pos += 1
        else:
            out.extend(line_buf[pos : pos + ctrl])
            pos += ctrl
    return bytes(out[:width])


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12:
        raise HaloError("truncated HALO container")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise HaloError("bad HALO magic")
    cut_len = struct.unpack_from("<I", data, 4)[0]
    cut = data[8 : 8 + cut_len]
    pal_len = struct.unpack_from("<I", data, 8 + cut_len)[0]
    if pal_len != 0:
        raise HaloError("PAL palette decoding is not yet supported")
    width, height, reserved = struct.unpack_from("<HHH", cut, 0)
    pos = 6
    rgb = bytearray(width * height * 3)
    for y in range(height):
        line_bytes = struct.unpack_from("<H", cut, pos)[0]
        pos += 2
        row = _decode_cut_row_basic(cut[pos : pos + line_bytes], width)
        pos += line_bytes
        for x, idx in enumerate(row):
            off = (y * width + x) * 3
            rgb[off] = idx
            rgb[off + 1] = idx
            rgb[off + 2] = idx
    return {
        "width": width,
        "height": height,
        "has_palette": False,
        "pixels": width * height,
        "first_row": [list(rgb[i * 3 : i * 3 + 3]) for i in range(min(width, 8))],
        "picture_crc32": f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}",
    }
