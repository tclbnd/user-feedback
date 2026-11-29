"""QuickTime 8BPS (.8bps): planar RGB/RGBA PackBits image decoder.

The on-disk plane order follows the QuickTime ImageDescription component
(blue, red, green[, alpha]); the decoded output is rearranged into the target
planar layout used by FFmpeg's 8BPS decoder (GBRP / GBRAP):

    8 bpp  -> PAL8  : 1 plane,  [Y]
    24 bpp -> GBRP  : 3 planes, [G, B, R]
    32 bpp -> GBRAP : 4 planes, [G, B, R, A]

The RLE layer is the QuickTime variant of PackBits.  Besides the classic
control codes (0..127 literal, 128 no-op, 129..255 repeat), 0x80 doubles as
an escape prefix for an extended repeat run.  A plain PackBits repeat can
cover at most 128 samples, so wider scan lines need this extension:

    0x80, <u16 big-endian count>, <value>  ->  count copies of value

Because bare 0x80 is also the PackBits no-op, the escape is only recognised
when more than 128 samples still have to be written on the current line (the
only situation in which a normal repeat cannot finish the row); otherwise the
byte is treated as a no-op.

Runs that would run past the end of a scan line are clamped to the line width
(overflow tolerance) instead of corrupting the following row, while reading
past the declared compressed payload is reported as a truncated stream.
"""
import struct
import zlib

MAGIC = b"8BPSIMG0"
HEADER_SIZE = 13
LONG_RUN_ESCAPE = 0x80
# A classic PackBits repeat (control code 129..255) covers at most 128
# samples.  The 0x80 extended escape only exists to exceed that limit.
PACKBITS_MAX_RUN = 128


class BpsError(ValueError):
    pass


# bpp -> (number of planes, planemap).  Each planemap entry gives the source
# (on-disk) plane index that lands at that target output plane index.
_DEPTH_CONFIG = {
    8: (1, (0,)),                 # PAL8
    24: (3, (2, 0, 1)),           # source B,R,G   -> target G,B,R (GBRP)
    32: (4, (2, 0, 1, 3)),        # source B,R,G,A -> target G,B,R,A (GBRAP)
}


def _decode_row(buf, dp, buf_end, width):
    """Decode one PackBits scan line into exactly ``width`` samples.

    ``dp`` is the first compressed byte of the row.  A row's PackBits stream
    is allowed to spill past its declared per-line length, so the only hard
    boundary is the whole payload (``buf_end``).  Output is always clamped to
    ``width`` so overlong runs merely fill the remainder of the line.
    Returns the decoded samples and the final read offset.
    """
    out = bytearray(width)
    pix = 0

    while pix < width:
        if dp >= buf_end:
            # No compressed bytes left anywhere while samples are missing.
            raise BpsError("truncated 8BPS row: scan line ended before row width")
        code = buf[dp]
        dp += 1

        if code < LONG_RUN_ESCAPE:
            # Literal run: code + 1 raw bytes follow.
            count = code + 1
            if dp + count > buf_end:
                raise BpsError("truncated 8BPS row: literal run overruns payload")
            take = min(count, width - pix)
            out[pix:pix + take] = buf[dp:dp + take]
            dp += count
            pix += take

        elif code == LONG_RUN_ESCAPE:
            # 0x80 is the classic PackBits no-op, but in the 8BPS variant it
            # doubles as the extended long-repeat escape.  Disambiguate via
            # the PackBits run limit: a normal repeat can never fill more than
            # 128 samples, so the escape is only meaningful (and only valid)
            # when more than 128 samples of the current line remain.
            remaining = width - pix
            if remaining > PACKBITS_MAX_RUN and dp + 3 <= buf_end:
                count = struct.unpack_from(">H", buf, dp)[0]
                value = buf[dp + 2]
                dp += 3
                if count == 0:
                    continue
                take = min(count, remaining)
                out[pix:pix + take] = bytes([value]) * take
                pix += take
            else:
                # Bare no-op marker; any following bytes are new control codes.
                continue
        else:
            # Repeat run: 257 - code copies of the next byte.
            if dp >= buf_end:
                raise BpsError("truncated 8BPS row: repeat value missing")
            value = buf[dp]
            dp += 1
            count = 257 - code
            take = min(count, width - pix)
            out[pix:pix + take] = bytes([value]) * take
            pix += take

    return out, dp


def parse(data):
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BpsError("8BPS input must be bytes-like")
    if len(data) < HEADER_SIZE or bytes(data[:8]) != MAGIC:
        raise BpsError("not an 8BPS image")

    width, height, bpp = struct.unpack_from("<HHB", data, 8)
    if not width or not height:
        raise BpsError("invalid 8BPS dimensions")

    config = _DEPTH_CONFIG.get(bpp)
    if config is None:
        raise BpsError("unsupported 8BPS depth: %d" % bpp)
    planes, planemap = config

    buf = bytes(data[HEADER_SIZE:])
    buf_size = len(buf)
    table_size = planes * height * 2

    # Payload lower bound: there must be room for every per-line length
    # table entry.  Zero-length scan lines are legal (blank rows), so the
    # encoded streams themselves may contribute no further bytes; segment
    # walking below then catches any declared row that runs past the stream.
    if buf_size < table_size:
        raise BpsError("8BPS payload too small")

    line_lengths = [
        struct.unpack_from(">H", buf, (p * height + row) * 2)[0]
        for p in range(planes)
        for row in range(height)
    ]

    # Decode into the on-disk (source) plane order first.  The compressed
    # streams are walked with one continuous cursor: a row whose PackBits
    # data spills past its declared per-line length keeps reading the bytes
    # that follow (FFmpeg's decoder behaves the same way), while the declared
    # length table is still validated against the end of the payload.
    src_planes = [bytearray(width * height) for _ in range(planes)]
    dp = table_size
    for p in range(planes):
        dst = src_planes[p]
        for row in range(height):
            dlen = line_lengths[p * height + row]
            if dp + dlen > buf_size:
                raise BpsError("truncated row payload")
            if dlen:
                samples, dp = _decode_row(buf, dp, buf_size, width)
                dst[row * width:(row + 1) * width] = samples
            else:
                # Zero-length rows contribute no compressed bytes.
                dp += dlen

    # Rearrange source planes into the target colour-plane layout.
    out_planes = [src_planes[src] for src in planemap]
    blob = b"".join(bytes(plane) for plane in out_planes)
    return {
        "width": width,
        "height": height,
        "bpp": bpp,
        "planes": planes,
        "plane_crcs": ["%08x" % zlib.crc32(plane) for plane in out_planes],
        "picture_crc32": "%08x" % zlib.crc32(blob),
    }
