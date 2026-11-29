"""Khoros VIFF (.xv) scientific image decoder.

Implements the native Khoros VIFF 1024-byte header layout:

    byte   0      identifier (0xAB)
    byte   1      file_type
    byte   2      release
    byte   3      version
    byte   4      machine_dependency (2 = big-endian, 4/8 = little-endian)
    bytes  8-519  comment
    long   520    row_size           (width, in pixels)
    long   524    col_size           (height, in pixels)
    long   528    subrow_size
    long   560    num_data_bands     (1..4)
    long   564    data_storage_type  (0=bit, 1=byte, 2=16-bit, 4=32-bit, 5=float32)
    long   568    data_encode_scheme (0 = raw)
    long   572    map_scheme         (0=none, 1=one per band, 2=shared, 3=cycle)
    long   576    map_storage_type   (1 = byte)
    long   580    num_of_maps        (lookup tables per band set)
    long   584    map_row_size       (entries per lookup table)
    long   588    map_col_size
    long   592    map_enable

All longs are 32-bit words in the byte order selected by
``machine_dependency``.  The header is followed by the planar color
lookup tables (if any) and then the band-sequential pixel planes.
"""
import struct
import zlib

HEADER_SIZE = 1024
VFF_IDENT = 0xAB

# machine_dependency values
MACHINE_BIG_ENDIAN = 2
MACHINE_LITTLE_ENDIAN = 4
MACHINE_LITTLE_ENDIAN_ALT = 8

# data_storage_type values
STORAGE_BIT = 0
STORAGE_BYTE = 1
STORAGE_SHORT = 2
STORAGE_INT = 4
STORAGE_FLOAT = 5

# data_encode_scheme values
ENCODE_RAW = 0

# map_scheme values
MAP_NONE = 0
MAP_ONEPERBAND = 1
MAP_SHARED = 2
MAP_CYCLE = 3

# map_storage_type values
MAP_STORAGE_BYTE = 1

# header field offsets
_OFF_ROW_SIZE = 520
_OFF_COL_SIZE = 524
_OFF_NUM_DATA_BANDS = 560
_OFF_DATA_STORAGE_TYPE = 564
_OFF_DATA_ENCODE_SCHEME = 568
_OFF_MAP_SCHEME = 572
_OFF_MAP_STORAGE_TYPE = 576
_OFF_NUM_OF_MAPS = 580
_OFF_MAP_ROW_SIZE = 584
_OFF_MAP_ENABLE = 592

_STRUCT_CODE = {STORAGE_SHORT: "H", STORAGE_INT: "I", STORAGE_FLOAT: "f"}
_ITEM_SIZE = {STORAGE_BYTE: 1, STORAGE_SHORT: 2, STORAGE_INT: 4, STORAGE_FLOAT: 4}


class ViffError(ValueError):
    pass


def _unpack_bits(plane, width, height):
    """Unpack a 1-bit plane (rows byte-aligned, MSB first) into 0/1 values."""
    row_bytes = (width + 7) // 8
    vals = []
    for y in range(height):
        row = plane[y * row_bytes:(y + 1) * row_bytes]
        for x in range(width):
            vals.append((row[x >> 3] >> (7 - (x & 7))) & 1)
    return vals


def _normalize_planes(planes):
    """Globally linearly normalize all bands to the 0..255 range."""
    lo = min(min(p) for p in planes)
    hi = max(max(p) for p in planes)
    if hi > lo:
        scale = 255.0 / (hi - lo)
        return [[int((v - lo) * scale + 0.5) for v in p] for p in planes]
    return [[0] * len(p) for p in planes]


def _assemble_rgba(byte_planes, bands):
    """Interleave per-band byte planes into (R, G, B, A) tuples."""
    out = []
    if bands == 1:
        for v in byte_planes[0]:
            out.append((v, v, v, 255))
    elif bands == 2:  # grayscale + alpha
        for g, a in zip(*byte_planes):
            out.append((g, g, g, a))
    elif bands == 3:
        for r, g, b in zip(*byte_planes):
            out.append((r, g, b, 255))
    else:
        for r, g, b, a in zip(*byte_planes):
            out.append((r, g, b, a))
    return out


def _apply_colormap(planes, maps, num_maps, map_scheme, map_row, bands):
    """Map pixel values through the planar lookup tables to RGBA tuples."""

    def lookup(map_index, value):
        if not 0 <= value < map_row:
            raise ViffError(
                "colormap index %d out of range (table holds %d entries)"
                % (value, map_row))
        return maps[map_index][value]

    if num_maps >= 3:
        # Palette image: band 0 indexes the R, G, B (, A) tables.  For
        # ONEPERBAND the first band's tables are maps[0:num_maps]; for
        # SHARED/CYCLE every band shares maps[0:num_maps].
        out = []
        for v in planes[0]:
            r = lookup(0, v)
            g = lookup(1, v)
            b = lookup(2, v)
            a = lookup(3, v) if num_maps >= 4 else 255
            out.append((r, g, b, a))
        return out
    if num_maps == 2:  # grayscale + alpha palette
        out = []
        for v in planes[0]:
            g = lookup(0, v)
            out.append((g, g, g, lookup(1, v)))
        return out
    # num_maps == 1: one table per band (ONEPERBAND) or one shared table
    mapped = []
    for bnd in range(bands):
        m = bnd if map_scheme == MAP_ONEPERBAND else 0
        mapped.append([lookup(m, v) for v in planes[bnd]])
    return _assemble_rgba(mapped, bands)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE:
        raise ViffError("truncated VIFF header")
    data = bytes(data)
    if data[0] != VFF_IDENT:
        raise ViffError("bad VIFF identifier")

    mach = data[4]
    if mach == MACHINE_BIG_ENDIAN:
        en, endian = ">", "BE"
    elif mach in (MACHINE_LITTLE_ENDIAN, MACHINE_LITTLE_ENDIAN_ALT):
        en, endian = "<", "LE"
    else:
        raise ViffError("unknown machine_dependency: %d" % mach)

    def field(off):
        return struct.unpack_from(en + "I", data, off)[0]

    width = field(_OFF_ROW_SIZE)
    height = field(_OFF_COL_SIZE)
    bands = field(_OFF_NUM_DATA_BANDS)
    storage = field(_OFF_DATA_STORAGE_TYPE)
    encode = field(_OFF_DATA_ENCODE_SCHEME)
    map_scheme = field(_OFF_MAP_SCHEME)
    map_storage = field(_OFF_MAP_STORAGE_TYPE)
    num_maps = field(_OFF_NUM_OF_MAPS)
    map_row = field(_OFF_MAP_ROW_SIZE)

    if width < 1 or height < 1:
        raise ViffError("bad image dimensions: %dx%d" % (width, height))
    if not 1 <= bands <= 4:
        raise ViffError("unsupported band count: %d" % bands)
    if encode != ENCODE_RAW:
        raise ViffError("unsupported data_encode_scheme: %d" % encode)
    if storage not in (STORAGE_BIT, STORAGE_BYTE, STORAGE_SHORT,
                       STORAGE_INT, STORAGE_FLOAT):
        raise ViffError("unsupported data_storage_type: %d" % storage)

    has_colormap = map_scheme != MAP_NONE and num_maps > 0
    offset = HEADER_SIZE

    maps = []
    if has_colormap:
        if map_scheme not in (MAP_ONEPERBAND, MAP_SHARED, MAP_CYCLE):
            raise ViffError("unsupported map_scheme: %d" % map_scheme)
        if map_storage != MAP_STORAGE_BYTE:
            raise ViffError("unsupported map_storage_type: %d" % map_storage)
        if map_row < 1:
            raise ViffError("empty colormap")
        total_maps = num_maps * bands if map_scheme == MAP_ONEPERBAND else num_maps
        map_bytes = total_maps * map_row
        if len(data) < offset + map_bytes:
            raise ViffError("truncated colormap data")
        for i in range(total_maps):
            base = offset + i * map_row
            maps.append(data[base:base + map_row])
        offset += map_bytes

    npix = width * height
    if storage == STORAGE_BIT:
        plane_bytes = ((width + 7) // 8) * height
    else:
        plane_bytes = npix * _ITEM_SIZE[storage]
    if len(data) < offset + plane_bytes * bands:
        raise ViffError("truncated pixel data")

    planes = []
    for bnd in range(bands):
        base = offset + bnd * plane_bytes
        plane = data[base:base + plane_bytes]
        if storage == STORAGE_BIT:
            vals = _unpack_bits(plane, width, height)
        elif storage == STORAGE_BYTE:
            vals = list(plane)
        else:
            code = _STRUCT_CODE[storage]
            vals = list(struct.unpack(en + code * npix, plane))
        planes.append(vals)

    if has_colormap:
        rgba = _apply_colormap(planes, maps, num_maps, map_scheme, map_row, bands)
    else:
        if storage == STORAGE_BYTE:
            byte_planes = planes
        else:
            byte_planes = _normalize_planes(planes)
        rgba = _assemble_rgba(byte_planes, bands)

    buf = bytearray()
    for px in rgba:
        buf += bytes(px)
    crc = zlib.crc32(bytes(buf)) & 0xFFFFFFFF

    return {
        "width": width,
        "height": height,
        "endian": endian,
        "bands": bands,
        "storage_type": storage,
        "has_colormap": has_colormap,
        "pixels": npix,
        "first_row": [list(px) for px in rgba[:min(8, width)]],
        "picture_crc32": "%08x" % crc,
    }
