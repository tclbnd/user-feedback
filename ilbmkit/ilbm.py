"""Amiga IFF ILBM (FORM ILBM) planar image decoder."""
import struct
import zlib


class IlbmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise IlbmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[0:4] != b"FORM" or buf[8:12] != b"ILBM":
        raise IlbmError("invalid FORM ILBM header")

    form_size = struct.unpack_from(">I", buf, 4)[0]
    if form_size < 4 or 8 + form_size > len(buf):
        raise IlbmError("invalid or truncated FORM size")
    form_end = 8 + form_size

    bmhd = None
    cmap = None
    body = None

    pos = 12
    while pos + 8 <= form_end:
        cid = buf[pos : pos + 4]
        csize = struct.unpack_from(">I", buf, pos + 4)[0]
        pos += 8
        if pos + csize > form_end:
            raise IlbmError(f"truncated IFF chunk {cid!r}")
        cdata = buf[pos : pos + csize]
        pos += csize
        if cid == b"BMHD":
            bmhd = cdata
        elif cid == b"CMAP":
            cmap = cdata
        elif cid == b"BODY":
            body = cdata

    if bmhd is None or len(bmhd) < 20 or cmap is None or body is None:
        raise IlbmError("missing required ILBM chunks")
    if len(cmap) == 0 or len(cmap) % 3 != 0:
        raise IlbmError("invalid CMAP chunk")

    width, height, _x, _y, n_planes, masking, compression, _pad1, _trans, _xa, _ya, _pw, _ph = (
        struct.unpack_from(">HHhhBBBBHBBhh", bmhd, 0)
    )
    if width <= 0 or height <= 0 or n_planes < 1 or n_planes > 8:
        raise IlbmError("invalid BMHD parameters")
    if compression != 0:
        raise IlbmError("compressed BODY is not supported yet")

    palette = [(cmap[i], cmap[i + 1], cmap[i + 2]) for i in range(0, len(cmap), 3)]
    row_bytes = (width + 7) // 8
    expected = height * n_planes * row_bytes
    if len(body) < expected:
        raise IlbmError("truncated BODY payload")

    rgb = bytearray()
    for y in range(height):
        row_off = y * n_planes * row_bytes
        vals = [0] * width
        for p in range(n_planes):
            p_off = row_off + p * row_bytes
            bit_val = 1 << p
            for x in range(width):
                if (body[p_off + (x >> 3)] >> (7 - (x & 7))) & 1:
                    vals[x] |= bit_val
        for v in vals:
            if v >= len(palette):
                raise IlbmError(f"palette index {v} out of range")
            rgb.extend(palette[v])

    first_row = [list(rgb[i * 3 : i * 3 + 3]) for i in range(min(8, width))]
    return {
        "width": width,
        "height": height,
        "n_planes": n_planes,
        "compression": "none",
        "masking": masking,
        "transparent_color": None,
        "mode": "indexed",
        "palette_colors": len(palette),
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}",
    }
