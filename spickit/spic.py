"""Softimage PIC raster image decoder.

The 104-byte fixed header is followed by a chain of channel packets.  Each
packet describes one or more of the ``R``/``G``/``B``/``A`` channels (bit
mask ``0x80``/``0x40``/``0x20``/``0x10``) and how its scanlines are stored:

* ``PACKING_RAW`` (0) -- width * channel_count raw bytes per scanline;
* ``PACKING_MIXED_RLE`` (2) -- per-scanline run length encoding made of
  literal runs, short repeat runs and 16-bit extended long repeat runs.

Packets are chained through their first byte: a non-zero value means another
packet follows, zero terminates the chain.  Every channel may appear at most
once across the whole chain.
"""
import struct
import zlib

MAGIC = 0x5380F634
ID_TAG = b"PICT"
HEADER_SIZE = 104

PACKING_RAW = 0
PACKING_MIXED_RLE = 2
_KNOWN_PACKINGS = (PACKING_RAW, PACKING_MIXED_RLE)

# Channel bit masks, ordered R, G, B, A.  The low nibble of a packet mask is
# reserved and must be zero.
CHANNEL_BITS = ((0x80, 0), (0x40, 1), (0x20, 2), (0x10, 3))
CHANNEL_LETTERS = {0x80: "R", 0x40: "G", 0x20: "B", 0x10: "A"}
VALID_MASK_BITS = 0xF0
PACKET_SIZE = 8

# Mixed-RLE control code: a control byte of 0xFF means the next two bytes
# hold a big-endian 16-bit extended long repeat pixel count.
_EXTENDED_RUN = 0xFF


class SpicError(ValueError):
    pass


def _need(data, pos, size, what):
    """Ensure ``size`` bytes are available at ``pos``."""
    if pos + size > len(data):
        raise SpicError("truncated Softimage PIC data while reading %s" % what)


def _read_packets(data, pos):
    """Parse the chained channel packet list.

    Returns ``(packets, pos)`` where each packet is a dict with ``mask``,
    ``channels`` (canvas component indices) and ``packing``.
    """
    packets = []
    seen_channels = set()
    while True:
        _need(data, pos, 4, "channel packet")
        chained, size, packing, mask = struct.unpack_from(">BBBB", data, pos)
        pos += 4
        if size != PACKET_SIZE:
            raise SpicError("unsupported channel packet size %d" % size)
        if packing not in _KNOWN_PACKINGS:
            raise SpicError("unsupported channel packing %d" % packing)
        if mask & ~VALID_MASK_BITS:
            raise SpicError("reserved/unknown channel mask bits 0x%02X" % mask)
        channels = [index for bit, index in CHANNEL_BITS if mask & bit]
        if not channels:
            raise SpicError("channel packet 0x%02X carries no channels" % mask)
        duplicates = seen_channels.intersection(channels)
        if duplicates:
            names = "".join(
                CHANNEL_LETTERS[bit] for bit, index in CHANNEL_BITS if index in duplicates
            )
            raise SpicError("duplicate channel packet(s): %s" % names)
        seen_channels.update(channels)
        packets.append(
            {
                "mask": mask,
                "channels": channels,
                "packing": packing,
                "chained": chained,
            }
        )
        if chained == 0:
            break
        if len(packets) >= len(CHANNEL_BITS):
            raise SpicError("channel packet chain is too long")
    return packets, pos


def _put_literal(data, src, canvas, row_base, start, count, indices):
    """Copy ``count`` interleaved literal pixels from ``data[src:]``."""
    nch = len(indices)
    for i in range(count):
        pixel = row_base + (start + i) * 4
        s = src + i * nch
        for k, component in enumerate(indices):
            canvas[pixel + component] = data[s + k]


def _put_run(data, src, canvas, row_base, start, count, indices):
    """Repeat the value at ``data[src:]`` for ``count`` pixels."""
    for i in range(count):
        pixel = row_base + (start + i) * 4
        for k, component in enumerate(indices):
            canvas[pixel + component] = data[src + k]


def _check_row_width(count, run_length, width, row, kind):
    """Ensure a run does not push the scanline past ``width`` pixels."""
    if count + run_length > width:
        raise SpicError(
            "scanline %d overflow: %s run of %d pixel(s) exceeds row width %d"
            % (row, kind, run_length, width)
        )


def _decode_raw_scanline(data, pos, canvas, row_base, width, indices, row):
    nch = len(indices)
    need = width * nch
    _need(data, pos, need, "raw scanline %d" % row)
    _put_literal(data, pos, canvas, row_base, 0, width, indices)
    return pos + need


def _decode_rle_scanline(data, pos, canvas, row_base, width, indices, row):
    """Decode one mixed-RLE scanline for a single channel packet.

    Run lengths count pixels.  For a packet carrying ``n`` channels each
    pixel is an interleaved tuple of ``n`` bytes, so a literal run stores
    ``length * n`` bytes and a repeat run stores one ``n``-byte tuple.

    Control byte semantics:

    * ``0x00..0x7F`` -- literal run of ``ctrl + 1`` pixels;
    * ``0x80..0xFE`` -- short repeat run of ``(ctrl & 0x7F) + 1`` pixels;
    * ``0xFF``        -- extended long repeat whose 16-bit big-endian
      pixel count follows the control byte, then the repeated tuple.

    Every run is checked against the row width so malformed streams cannot
    overrun a scanline.
    """
    nch = len(indices)
    count = 0  # number of decoded pixels so far
    while count < width:
        _need(data, pos, 1, "RLE control byte on scanline %d" % row)
        ctrl = data[pos]
        pos += 1
        if ctrl < 0x80:
            # Literal run: control 0..127 -> 1..128 pixels.
            run_length = ctrl + 1
            _check_row_width(count, run_length, width, row, "literal")
            byte_count = run_length * nch
            _need(data, pos, byte_count, "RLE literal run on scanline %d" % row)
            _put_literal(data, pos, canvas, row_base, count, run_length, indices)
            pos += byte_count
        elif ctrl < _EXTENDED_RUN:
            # Short repeat run: control 0x80..0xFE -> 1..127 pixels.
            run_length = (ctrl & 0x7F) + 1
            _check_row_width(count, run_length, width, row, "repeat")
            _need(data, pos, nch, "RLE repeat value on scanline %d" % row)
            _put_run(data, pos, canvas, row_base, count, run_length, indices)
            pos += nch
        else:
            # Extended long repeat run: 16-bit big-endian length, then tuple.
            _need(data, pos, 2, "RLE extended run length on scanline %d" % row)
            run_length = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            if run_length == 0:
                raise SpicError(
                    "zero-length extended RLE run on scanline %d" % row
                )
            _check_row_width(count, run_length, width, row, "extended repeat")
            _need(data, pos, nch, "RLE extended run value on scanline %d" % row)
            _put_run(data, pos, canvas, row_base, count, run_length, indices)
            pos += nch
        count += run_length
    return pos


def decode(data: bytes):
    """Decode a Softimage PIC image.

    Returns ``(info, canvas)`` where ``canvas`` is a row-major ``RGBA32``
    bytearray (missing alpha defaults to 255) and ``info`` describes the
    parsed header and channel packet chain.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise SpicError("Softimage PIC input must be bytes-like")
    if len(data) < HEADER_SIZE:
        raise SpicError("truncated Softimage PIC header")
    data = bytes(data)

    magic, version = struct.unpack_from(">If", data, 0)
    if magic != MAGIC:
        raise SpicError("bad Softimage PIC magic")
    if data[88:92] != ID_TAG:
        raise SpicError("bad Softimage PIC id tag")
    width, height, ratio, fields, pad = struct.unpack_from(">HHfHH", data, 92)
    if width == 0 or height == 0:
        raise SpicError("Softimage PIC image must have non-zero dimensions")

    packets, pos = _read_packets(data, HEADER_SIZE)

    canvas = bytearray(width * height * 4)
    # Alpha defaults to opaque for images without an alpha channel packet.
    has_alpha = any(3 in packet["channels"] for packet in packets)
    if not has_alpha:
        for i in range(width * height):
            canvas[i * 4 + 3] = 255

    # Scanline data is interleaved per row: for each row the packets appear
    # in header order (e.g. RGB row y, then A row y), then the next row.
    for y in range(height):
        row_base = y * width * 4
        for packet in packets:
            indices = packet["channels"]
            packing = packet["packing"]
            if packing == PACKING_RAW:
                pos = _decode_raw_scanline(
                    data, pos, canvas, row_base, width, indices, y
                )
            else:
                pos = _decode_rle_scanline(
                    data, pos, canvas, row_base, width, indices, y
                )

    info = {
        "width": width,
        "height": height,
        "fields": fields,
        "packets": packets,
        "packet_count": len(packets),
        "has_alpha": has_alpha,
    }
    return info, canvas


def parse(data: bytes) -> dict:
    """Decode ``data`` and return the JSON-serialisable summary."""
    info, canvas = decode(data)
    width = info["width"]
    height = info["height"]
    return {
        "width": width,
        "height": height,
        "fields": info["fields"],
        "packet_count": info["packet_count"],
        "has_alpha": info["has_alpha"],
        "pixels": width * height,
        "first_row": [
            list(canvas[i * 4 : i * 4 + 4]) for i in range(min(width, 8))
        ],
        "picture_crc32": f"{zlib.crc32(canvas) & 0xFFFFFFFF:08x}",
    }
