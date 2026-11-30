"""innoHeim/Rsupport RSCC screen capture (.rscc): tiled lossless decoder.

Packet layout (all integers little-endian)
------------------------------------------
``u16`` tile count ``N``.  ``N == 0`` is a heartbeat frame: the packet is
exactly those two bytes and carries no segments.

Tile-table segment (only present when ``N > 0``):

* raw ``N * 8`` bytes stored with no length prefix (the size is fixed by the
  tile count); or
* a variable length prefix followed by a zlib stream whose inflated size is
  ``N * 8`` bytes.  The compressed form is recognised because the byte right
  after the prefix starts with the zlib ``CMF``/``FLG`` header.

Each eight-byte entry is ``u16 x, u16 w, u16 y, u16 h``.  ``x``/``y`` name
the top-left corner (``y`` is measured from the top of the frame) and the
rectangle spans ``w`` columns and ``h`` rows.

Pixel segment (always length prefixed):

* one variable length prefix followed by exactly that many bytes;
* the payload is a zlib stream (inflating to the concatenated raw tile
  pixels) when it starts with a zlib header, otherwise it is raw.

Length prefix: lengths ``0..254`` use a single byte.  The escape byte
``0xFF`` is followed by a ``u16`` carrying the real length, which lets a
segment exceed 255 bytes.

Tile pixel rows are stored bottom-up (BMP style): stored row 0 is the
bottom row of the rectangle and is blitted onto canvas row ``y + h - 1``.
"""
import struct
import zlib

MAGIC = b"RSCCSEQ0"
TILE_ENTRY = 8
LEN_ESCAPE = 0xFF
VALID_BPP = (8, 16, 24, 32)
HEADER_SIZE = 15
# Upper bound on the decoded frame buffer (7680 x 4320 x 4 bytes ~= 127 MiB).
# A larger declaration cannot be a real screen and is rejected rather than
# allocating gigabytes of memory.
MAX_CANVAS_BYTES = 7680 * 4320 * 4

FAILED_FRAME = {
    "ok": False,
    "emitted": False,
    "keyframe": False,
    "tiles": 0,
    "crc32": None,
}


class RsccError(ValueError):
    pass


def _is_zlib_header(buf, pos):
    """Return True when ``buf[pos:pos+2]`` is a valid zlib CMF/FLG header."""
    if pos + 2 > len(buf):
        return False
    cmf, flg = buf[pos], buf[pos + 1]
    # CM == 8 selects the deflate method; the header must be a multiple of 31.
    return (cmf & 0x0F) == 8 and ((cmf << 8) | flg) % 31 == 0


def _read_length(buf, pos):
    """Read a variable length prefix, returning ``(length, new_pos)``."""
    if pos >= len(buf):
        raise RsccError("truncated length prefix")
    first = buf[pos]
    pos += 1
    if first != LEN_ESCAPE:
        return first, pos
    if pos + 2 > len(buf):
        raise RsccError("truncated escaped length")
    return struct.unpack_from("<H", buf, pos)[0], pos + 2


def _take(buf, pos, size):
    """Slice exactly ``size`` bytes or raise on a truncated segment."""
    if size < 0 or pos + size > len(buf):
        raise RsccError("truncated segment")
    return buf[pos:pos + size], pos + size


def _inflate(blob, expected):
    try:
        out = zlib.decompress(blob)
    except zlib.error as exc:  # pragma: no cover - exercised via bad payloads
        raise RsccError("bad zlib payload: %s" % exc)
    if len(out) != expected:
        raise RsccError("decompressed size mismatch")
    return out


def _take_segment(buf, pos, expected):
    """Read a length-prefixed segment and return its decoded bytes.

    The segment starts with a variable length prefix naming the number of
    payload bytes that follow.  A payload beginning with a zlib header is
    inflated and must expand to ``expected`` bytes; a raw payload must itself
    be exactly ``expected`` bytes.
    """
    size, pos = _read_length(buf, pos)
    blob, pos = _take(buf, pos, size)
    if _is_zlib_header(blob, 0):
        return _inflate(blob, expected), pos
    if size != expected:
        raise RsccError("segment size mismatch")
    return blob, pos


def _table_is_compressed(pkt, pos, count):
    """Detect a length-prefixed compressed tile table without consuming it.

    A compressed table is a variable length prefix followed by a zlib stream,
    so the zlib ``CMF``/``FLG`` header sits at ``pos + 1`` (or at ``pos + 3``
    for the escaped ``0xFF`` + u16 prefix).  A raw table has no prefix: its
    first byte is the low byte of the first entry's ``x`` coordinate, so a
    zlib header found exactly at ``pos`` is entry data, not a stream.

    A candidate is accepted only when its blob inflates to exactly
    ``count * 8`` bytes, which disambiguates the rare raw entry whose first
    bytes happen to look like a zlib header.
    """
    if pos >= len(pkt):
        return False
    if pkt[pos] == LEN_ESCAPE:
        if pos + 4 > len(pkt):
            return False
        size = struct.unpack_from("<H", pkt, pos + 1)[0]
        header_at = pos + 3
    else:
        size = pkt[pos]
        header_at = pos + 1
    if not _is_zlib_header(pkt, header_at) or size == 0:
        return False
    if header_at + size > len(pkt):
        return False
    try:
        inflated = zlib.decompress(pkt[header_at:header_at + size])
    except zlib.error:
        return False
    return len(inflated) == count * TILE_ENTRY


def _take_table(pkt, pos, count):
    """Read the tile-table segment and return ``(tiles, new_pos)``.

    A raw table has a fixed ``count * 8`` byte size and is stored with no
    length prefix.  A compressed table is a length prefix followed by a zlib
    stream whose inflated size is ``count * 8`` bytes.
    """
    expected = count * TILE_ENTRY
    if _table_is_compressed(pkt, pos, count):
        data, pos = _take_segment(pkt, pos, expected)
    else:
        data, pos = _take(pkt, pos, expected)
    tiles = []
    for i in range(count):
        x, w, y, h = struct.unpack_from("<HHHH", data, i * TILE_ENTRY)
        tiles.append((x, w, y, h))
    return tiles, pos


def _take_pixels(pkt, pos, expected):
    """Read the length-prefixed pixel segment into raw tile pixels."""
    data, pos = _take_segment(pkt, pos, expected)
    return data, pos


def _covers_canvas(tiles, width, height):
    """Return True when the tile rectangles cover every canvas pixel."""
    covered = bytearray(width * height)
    for x, w, y, h in tiles:
        for row in range(y, y + h):
            base = row * width + x
            covered[base:base + w] = b"\x01" * w
    return all(covered)


def decode_frame(pkt, width, height, comp, canvas):
    """Decode one RSCC packet in place onto ``canvas`` and return its summary."""
    if len(pkt) < 2:
        raise RsccError("RSCC packet too small")
    count = struct.unpack_from("<H", pkt, 0)[0]
    pos = 2

    if count == 0:
        if len(pkt) != 2:
            raise RsccError("trailing bytes after heartbeat frame")
        return {"ok": True, "emitted": False, "keyframe": False,
                "tiles": 0, "crc32": None}

    tiles, pos = _take_table(pkt, pos, count)

    pixel_size = 0
    for x, w, y, h in tiles:
        if w == 0 or h == 0 or x + w > width or y + h > height:
            raise RsccError("invalid or out-of-bounds tile")
        pixel_size += w * h * comp

    pixels, pos = _take_pixels(pkt, pos, pixel_size)
    if pos != len(pkt):
        raise RsccError("trailing bytes in RSCC packet")

    # All validation has succeeded; only now mutate the shared canvas so a
    # bad frame can never leave a partially updated picture behind.
    keyframe = _covers_canvas(tiles, width, height)
    stride = width * comp
    offset = 0
    for x, w, y, h in tiles:
        row_bytes = w * comp
        for r in range(h):
            canvas_row = y + (h - 1 - r)  # stored rows are bottom-up
            dst = canvas_row * stride + x * comp
            canvas[dst:dst + row_bytes] = pixels[offset:offset + row_bytes]
            offset += row_bytes

    return {
        "ok": True,
        "emitted": True,
        "keyframe": keyframe,
        "tiles": count,
        "crc32": "%08x" % zlib.crc32(canvas),
    }


def parse(data):
    """Parse a complete RSCC sequence and return its frame summaries."""
    if len(data) < HEADER_SIZE or data[:8] != MAGIC:
        raise RsccError("not an RSCC sequence")
    width, height, bpp, count = struct.unpack_from("<HHBH", data, 8)
    if not width or not height or bpp not in VALID_BPP:
        raise RsccError("invalid RSCC header")
    comp = bpp // 8
    canvas_size = width * height * comp
    if canvas_size > MAX_CANVAS_BYTES:
        raise RsccError("declared frame buffer is too large")
    canvas = bytearray(canvas_size)
    pos = HEADER_SIZE
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise RsccError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        pkt, pos = _take(data, pos, n)
        try:
            frames.append(decode_frame(pkt, width, height, comp, canvas))
        except RsccError:
            # Bad frames are isolated: the canvas keeps its last good state.
            frames.append(dict(FAILED_FRAME))
    return {"width": width, "height": height, "bpp": bpp, "frames": frames}
