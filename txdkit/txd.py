"""RenderWare TXD (.txd) texture dictionary parser."""
import struct
import zlib


class TxdError(ValueError):
    pass


SEC_STRUCT = 0x0001
SEC_TEXTURE_NATIVE = 0x0015
SEC_TEX_DICTIONARY = 0x0016

RASTER_FORMAT_MASK = 0x0F00
RASTER_8888 = 0x0500
RASTER_PAL8 = 0x2000


def _read_cstr(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    return (raw[:nul] if nul != -1 else raw).decode("ascii", errors="replace")


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise TxdError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 24:
        raise TxdError("truncated TXD file")

    root_type, root_size, rw_version = struct.unpack_from("<III", buf, 0)
    if root_type != SEC_TEX_DICTIONARY:
        raise TxdError("not a TexDictionary")

    st_type, st_size, _ = struct.unpack_from("<III", buf, 12)
    if st_type != SEC_STRUCT or st_size < 4:
        raise TxdError("missing TexDictionary Struct")

    pos = 24 + st_size
    if pos + 24 > len(buf):
        raise TxdError("missing TextureNative")

    tn_type, tn_size, _ = struct.unpack_from("<III", buf, pos)
    if tn_type != SEC_TEXTURE_NATIVE:
        raise TxdError("expected TextureNative section")
    s_type, s_size, _ = struct.unpack_from("<III", buf, pos + 12)
    if s_type != SEC_STRUCT or s_size < 88:
        raise TxdError("invalid TextureNative Struct")

    hdr = pos + 24
    platform_id, _ = struct.unpack_from("<II", buf, hdr)
    name = _read_cstr(buf[hdr + 8 : hdr + 40])
    alpha_name = _read_cstr(buf[hdr + 40 : hdr + 72])
    raster_format, _, width, height, depth, mipmap_count, _, _ = struct.unpack_from("<IIHHBBBB", buf, hdr + 72)

    base_fmt = raster_format & RASTER_FORMAT_MASK
    count = width * height
    rgba = bytearray(count * 4)
    if not (raster_format & RASTER_PAL8) and base_fmt == RASTER_8888 and depth == 32:
        fmt_name = "8888"
        raw_pos = hdr + 88 + 4
        raw = buf[raw_pos : raw_pos + count * 4]
        for i in range(min(count, len(raw) // 4)):
            s = i * 4
            rgba[s] = raw[s + 2]
            rgba[s + 1] = raw[s + 1]
            rgba[s + 2] = raw[s]
            rgba[s + 3] = raw[s + 3]
    else:
        fmt_name = "pal8" if (raster_format & RASTER_PAL8) else "other"

    meta = {
        "name": name,
        "alpha_name": alpha_name,
        "platform_id": platform_id,
        "format": fmt_name,
        "width": width,
        "height": height,
        "depth": depth,
        "mipmap_count": mipmap_count,
    }
    first_row = [
        [rgba[i * 4], rgba[i * 4 + 1], rgba[i * 4 + 2], rgba[i * 4 + 3]]
        for i in range(min(8, width))
    ]
    return {
        "rw_version": rw_version,
        "texture_count": 1,
        "textures": [meta],
        "width": width,
        "height": height,
        "format": fmt_name,
        "pixels": count,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgba) & 0xFFFFFFFF:08x}",
    }
