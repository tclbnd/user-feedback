"""RenderWare TXD (.txd) texture dictionary parser.

Parses the RenderWare PC (Direct3D 8/9) ``TexDictionary`` /
``TextureNative`` binary stream and decodes uncompressed raster
mip level 0 of the primary texture to RGBA32.
"""
import struct
import zlib


class TxdError(ValueError):
    pass


SEC_STRUCT = 0x0001
SEC_EXTENSION = 0x0003
SEC_TEXTURE_NATIVE = 0x0015
SEC_TEX_DICTIONARY = 0x0016

RASTER_FORMAT_MASK = 0x0F00
RASTER_1555 = 0x0100
RASTER_565 = 0x0200
RASTER_8888 = 0x0500
RASTER_888 = 0x0600
RASTER_PAL8 = 0x2000

# base raster format -> (output name, expected bit depth, bytes per pixel)
_RASTER_FORMATS = {
    RASTER_8888: ("8888", 32, 4),
    RASTER_888: ("888", 24, 3),
    RASTER_565: ("565", 16, 2),
    RASTER_1555: ("1555", 16, 2),
}

_SUPPORTED_PLATFORMS = (8, 9)  # Direct3D 8 / Direct3D 9

# D3DFMT FourCC codes for DXT compressed rasters (unsupported).
_DXT_FOURCC = {
    0x31545844,  # 'DXT1'
    0x32545844,  # 'DXT2'
    0x33545844,  # 'DXT3'
    0x34545844,  # 'DXT4'
    0x35545844,  # 'DXT5'
}

_HEADER_SIZE = 12
_NATIVE_HEADER_SIZE = 88
_PALETTE_ENTRIES = 256


def _read_cstr(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    return (raw[:nul] if nul != -1 else raw).decode("ascii", errors="replace")


def _section_header(buf: bytes, pos: int, end: int, what: str):
    if pos + _HEADER_SIZE > end:
        raise TxdError("truncated %s section header" % what)
    sec_type, sec_size, _sec_version = struct.unpack_from("<III", buf, pos)
    if pos + _HEADER_SIZE + sec_size > end:
        raise TxdError("truncated %s section body" % what)
    return sec_type, sec_size


def _expand5(v: int) -> int:
    return (v << 3) | (v >> 2)


def _expand6(v: int) -> int:
    return (v << 2) | (v >> 4)


def _decode_level0(fmt_name: str, raw: bytes, count: int, palette: bytes) -> bytearray:
    rgba = bytearray(count * 4)
    if fmt_name == "8888":
        for i in range(count):
            s = i * 4
            rgba[s] = raw[s + 2]
            rgba[s + 1] = raw[s + 1]
            rgba[s + 2] = raw[s]
            rgba[s + 3] = raw[s + 3]
    elif fmt_name == "888":
        for i in range(count):
            s = i * 3
            d = i * 4
            rgba[d] = raw[s + 2]
            rgba[d + 1] = raw[s + 1]
            rgba[d + 2] = raw[s]
            rgba[d + 3] = 0xFF
    elif fmt_name == "565":
        for i in range(count):
            (v,) = struct.unpack_from("<H", raw, i * 2)
            d = i * 4
            rgba[d] = _expand5((v >> 11) & 0x1F)
            rgba[d + 1] = _expand6((v >> 5) & 0x3F)
            rgba[d + 2] = _expand5(v & 0x1F)
            rgba[d + 3] = 0xFF
    elif fmt_name == "1555":
        for i in range(count):
            (v,) = struct.unpack_from("<H", raw, i * 2)
            d = i * 4
            rgba[d] = _expand5((v >> 10) & 0x1F)
            rgba[d + 1] = _expand5((v >> 5) & 0x1F)
            rgba[d + 2] = _expand5(v & 0x1F)
            rgba[d + 3] = 0xFF if (v & 0x8000) else 0x00
    elif fmt_name == "pal8":
        for i in range(count):
            p = raw[i] * 4
            d = i * 4
            rgba[d] = palette[p]
            rgba[d + 1] = palette[p + 1]
            rgba[d + 2] = palette[p + 2]
            rgba[d + 3] = palette[p + 3]
    else:  # pragma: no cover - guarded by format selection
        raise TxdError("unsupported raster format")
    return rgba


def _parse_texture_native(buf: bytes, pos: int, end: int):
    """Parse one TextureNative section at ``pos``.

    Returns ``(meta, rgba_level0, next_pos)``.
    """
    sec_type, sec_size = _section_header(buf, pos, end, "TextureNative")
    if sec_type != SEC_TEXTURE_NATIVE:
        raise TxdError("expected TextureNative section, got 0x%04x" % sec_type)
    tn_end = pos + _HEADER_SIZE + sec_size

    s_type, s_size = _section_header(
        buf, pos + _HEADER_SIZE, tn_end, "TextureNative Struct"
    )
    if s_type != SEC_STRUCT or s_size < _NATIVE_HEADER_SIZE:
        raise TxdError("invalid TextureNative Struct")

    hdr = pos + 2 * _HEADER_SIZE
    struct_end = hdr + s_size

    platform_id, _filter_flags = struct.unpack_from("<II", buf, hdr)
    if platform_id not in _SUPPORTED_PLATFORMS:
        raise TxdError("unsupported platform id %d" % platform_id)
    name = _read_cstr(buf[hdr + 8 : hdr + 40])
    alpha_name = _read_cstr(buf[hdr + 40 : hdr + 72])
    (raster_format, d3d_format, width, height,
     depth, mipmap_count, _raster_type, _flags) = struct.unpack_from(
        "<IIHHBBBB", buf, hdr + 72
    )

    if d3d_format in _DXT_FOURCC:
        raise TxdError("compressed (DXT) rasters are not supported")
    if width == 0 or height == 0:
        raise TxdError("invalid raster dimensions %dx%d" % (width, height))
    if mipmap_count == 0:
        raise TxdError("texture has no mipmaps")

    if raster_format & RASTER_PAL8:
        fmt_name, expected_depth, bpp = "pal8", 8, 1
    else:
        base_fmt = raster_format & RASTER_FORMAT_MASK
        if base_fmt not in _RASTER_FORMATS:
            raise TxdError(
                "unsupported raster format 0x%04x" % (raster_format & 0xFF00)
            )
        fmt_name, expected_depth, bpp = _RASTER_FORMATS[base_fmt]
    if depth != expected_depth:
        raise TxdError(
            "bit depth %d does not match raster format %s (expected %d)"
            % (depth, fmt_name, expected_depth)
        )

    p = hdr + _NATIVE_HEADER_SIZE
    palette = b""
    if fmt_name == "pal8":
        pal_size = _PALETTE_ENTRIES * 4
        if p + pal_size > struct_end:
            raise TxdError("truncated palette")
        palette = buf[p : p + pal_size]
        p += pal_size

    level0 = None
    for level in range(mipmap_count):
        if p + 4 > struct_end:
            raise TxdError("truncated mipmap %d header" % level)
        (mip_size,) = struct.unpack_from("<I", buf, p)
        p += 4
        mip_w = max(1, width >> level)
        mip_h = max(1, height >> level)
        expected = mip_w * mip_h * bpp
        if mip_size != expected:
            raise TxdError(
                "mipmap %d size mismatch: declared %d bytes, expected %d"
                % (level, mip_size, expected)
            )
        if p + mip_size > struct_end:
            raise TxdError("truncated mipmap %d data" % level)
        if level == 0:
            level0 = buf[p : p + mip_size]
        p += mip_size
    if p != struct_end:
        raise TxdError("trailing bytes in TextureNative Struct")

    rgba = _decode_level0(fmt_name, level0, width * height, palette)

    # Skip optional Extension sections inside the TextureNative.
    q = struct_end
    while q < tn_end:
        e_type, e_size = _section_header(buf, q, tn_end, "TextureNative Extension")
        if e_type != SEC_EXTENSION:
            raise TxdError("unexpected section 0x%04x in TextureNative" % e_type)
        q += _HEADER_SIZE + e_size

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
    return meta, rgba, tn_end


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise TxdError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 2 * _HEADER_SIZE + 4:
        raise TxdError("truncated TXD file")

    root_type, root_size, rw_version = struct.unpack_from("<III", buf, 0)
    if root_type != SEC_TEX_DICTIONARY:
        raise TxdError("not a TexDictionary")
    root_end = _HEADER_SIZE + root_size
    if root_end > len(buf):
        raise TxdError("truncated TexDictionary body")
    if root_end != len(buf):
        raise TxdError("trailing bytes after TexDictionary")

    st_type, st_size = _section_header(buf, _HEADER_SIZE, root_end, "TexDictionary Struct")
    if st_type != SEC_STRUCT or st_size < 4:
        raise TxdError("missing TexDictionary Struct")
    (texture_count,) = struct.unpack_from("<H", buf, 2 * _HEADER_SIZE)
    if texture_count == 0:
        raise TxdError("empty texture dictionary")

    pos = 2 * _HEADER_SIZE + st_size
    textures = []
    primary_rgba = None
    while len(textures) < texture_count:
        if pos >= root_end:
            raise TxdError(
                "texture count mismatch: expected %d, found %d"
                % (texture_count, len(textures))
            )
        (sec_type,) = struct.unpack_from("<I", buf, pos)
        if sec_type == SEC_EXTENSION:
            _, e_size = _section_header(buf, pos, root_end, "Extension")
            pos += _HEADER_SIZE + e_size
            continue
        meta, rgba, pos = _parse_texture_native(buf, pos, root_end)
        if not textures:
            primary_rgba = rgba
        textures.append(meta)

    # Optional trailing Extension sections of the dictionary.
    while pos < root_end:
        e_type, e_size = _section_header(buf, pos, root_end, "Extension")
        if e_type != SEC_EXTENSION:
            raise TxdError("unexpected section 0x%04x in TexDictionary" % e_type)
        pos += _HEADER_SIZE + e_size

    primary = textures[0]
    width, height = primary["width"], primary["height"]
    count = width * height
    first_row = [
        [primary_rgba[i * 4], primary_rgba[i * 4 + 1],
         primary_rgba[i * 4 + 2], primary_rgba[i * 4 + 3]]
        for i in range(min(8, width))
    ]
    crc = "%08x" % (zlib.crc32(primary_rgba) & 0xFFFFFFFF)
    return {
        "rw_version": rw_version,
        "texture_count": texture_count,
        "textures": textures,
        "width": width,
        "height": height,
        "format": primary["format"],
        "pixels": count,
        "first_row": first_row,
        "picture_crc32": crc,
    }
