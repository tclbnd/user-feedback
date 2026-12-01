"""Sony PlayStation MDEC (Motion Decoder) ``.mdec`` decoder.

Implements the ``PSXMDEC0`` container parser and the PlayStation MDEC
16-bit RLE intra macroblock video pipeline.  The block decoding order,
quantization matrix and IDCT follow the PSX-SPX MDEC hardware specification
and FFmpeg's ``libavcodec/mdec.c``; the container and returned structure are
defined by ``README.md``.

The on-disk frame bitstream is a sequence of 16-bit little-endian words.
Unpacking them with ``struct.unpack("<H")`` reconstructs the logical MDEC
halfwords whose top six bits hold the run / block-quantizer field and whose
low ten bits hold the signed level / DC value -- the same halfwords that a
``bswap16`` pass plus MSB-first bit reading would expose in
``libavcodec/mdec.c``.
"""

import math
import struct
import zlib


CONTAINER_MAGIC = b"PSXMDEC0"
FRAME_MAGIC = 0x3800
EOB_WORD = 0xFE00

#: Standard JPEG/MPEG zig-zag scan: scan index ``k`` -> raster position.
ZIGZAG = (
    0, 1, 8, 16, 9, 2, 3, 10,
    17, 24, 32, 25, 18, 11, 4, 5,
    12, 19, 26, 33, 40, 48, 41, 34,
    27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36,
    29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46,
    53, 60, 61, 54, 47, 55, 62, 63,
)

#: Fixed PSX MDEC 8x8 quantization matrix in raster order.
#: ``MDEC_QUANT[0] == 2`` is the DC quantizer.
MDEC_QUANT = (
    2, 16, 19, 22, 26, 27, 29, 34,
    2, 2, 24, 26, 27, 29, 34, 34,
    2, 24, 23, 26, 28, 34, 34, 40,
    24, 26, 28, 30, 35, 40, 40, 45,
    26, 28, 30, 35, 40, 45, 45, 51,
    28, 30, 35, 40, 45, 51, 51, 56,
    30, 35, 40, 45, 51, 56, 56, 62,
    35, 40, 45, 51, 56, 62, 62, 62,
)

#: Block order inside every macroblock: Cr, Cb, Y0..Y3.
BLOCK_COMPONENT = (0, 1, 2, 2, 2, 2)


class MdecError(ValueError):
    """Raised when a container or frame violates the MDEC format."""


def _clip(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _signed10(value):
    """Interpret the low ten bits of a word as a two's-complement value."""
    value &= 0x3FF
    return value - 1024 if value >= 512 else value


def _trunc_div8(value):
    """Truncation toward zero of ``value / 8`` (``value`` is an integer)."""
    if value >= 0:
        return value // 8
    return -((-value) // 8)


def _idct_8x8(block):
    """Orthogonal 2-D Type-II IDCT of one 8x8 coefficient block.

    Returns an 8x8 list of integer samples rounded with
    ``floor(v + 0.5)`` and clamped to ``[-128, 127]``.
    """
    result = [[0] * 8 for _ in range(8)]
    alpha = (1.0 / math.sqrt(2.0), 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0)
    # cosine[spatial][frequency] = cos((2*spatial + 1) * frequency * pi/16)
    cosine = [
        [math.cos((2 * spatial + 1) * freq * math.pi / 16.0) for freq in range(8)]
        for spatial in range(8)
    ]
    for y in range(8):
        cos_y = cosine[y]
        for x in range(8):
            cos_x = cosine[x]
            total = 0.0
            for u in range(8):  # vertical frequency (block row)
                au = alpha[u]
                cy_u = cos_y[u]
                base = u * 8
                for v in range(8):  # horizontal frequency (block column)
                    coeff = block[base + v]
                    if coeff:
                        total += au * alpha[v] * coeff * cy_u * cos_x[v]
            sample = total / 4.0
            rounded = math.floor(sample + 0.5)
            result[y][x] = _clip(int(rounded), -128, 127)
    return result


def _color_rgb(y_sample, cr_sample, cb_sample):
    """Convert one clamped Y and chroma sample to clipped RGB24."""
    yv = y_sample + 128
    red = math.floor(yv + 1.402 * cr_sample + 0.5)
    green = math.floor(yv - 0.3437 * cb_sample - 0.7143 * cr_sample + 0.5)
    blue = math.floor(yv + 1.772 * cb_sample + 0.5)
    return (
        _clip(int(red), 0, 255),
        _clip(int(green), 0, 255),
        _clip(int(blue), 0, 255),
    )


def _decode_frame(frame):
    """Decode one complete MDEC frame (including its 12-byte header).

    Returns ``(width, height, qscale, version, macroblock_count, rgb)``
    where ``rgb`` is the tightly packed cropped RGB24 byte stream.
    """
    if len(frame) < 12:
        raise MdecError("truncated MDEC frame header")

    width, height, magic, qscale, version, reserved = struct.unpack_from(
        "<HHHHHH", frame, 0
    )

    if width == 0 or height == 0:
        raise MdecError("MDEC frame dimensions must be non-zero")
    if magic != FRAME_MAGIC:
        raise MdecError("invalid MDEC frame magic 0x%04X" % magic)
    if not 1 <= qscale <= 63:
        raise MdecError("MDEC qscale %d out of range (1..63)" % qscale)
    if version not in (2, 3):
        raise MdecError("unsupported MDEC version %d" % version)
    if reserved != 0:
        raise MdecError("MDEC frame reserved field must be zero")

    payload = frame[12:]
    if len(payload) < 2 or (len(payload) & 1):
        raise MdecError("MDEC bitstream must be an even-length byte stream")

    word_count = len(payload) // 2
    words = list(struct.unpack("<%dH" % word_count, payload))

    mb_w = (width + 15) // 16
    mb_h = (height + 15) // 16
    mb_count = mb_w * mb_h

    # Every one of the 6 blocks per macroblock needs at least a header word
    # and an end-of-block word; reject truncated streams before allocating
    # the reconstructed planes.
    if word_count < 12 * mb_count:
        raise MdecError("MDEC bitstream truncated before all macroblocks")

    plane_w = mb_w * 16
    plane_h = mb_h * 16
    chroma_w = mb_w * 8
    chroma_h = mb_h * 8
    y_plane = [[0] * plane_w for _ in range(plane_h)]
    cr_plane = [[0] * chroma_w for _ in range(chroma_h)]
    cb_plane = [[0] * chroma_w for _ in range(chroma_h)]

    # Version 3 keeps one predictor per component: Cr, Cb and shared Y.
    last_dc = [0, 0, 0]
    pos = 0

    for mx in range(mb_w):
        for my in range(mb_h):
            decoded = [None] * 6
            for block_index in range(6):
                if pos >= word_count:
                    raise MdecError("truncated MDEC block header")
                header = words[pos]
                pos += 1
                if header == EOB_WORD:
                    raise MdecError("MDEC block must start with a DC word")

                blk_q = (header >> 10) & 0x3F
                raw_dc = _signed10(header & 0x3FF)
                component = BLOCK_COMPONENT[block_index]

                if version == 2:
                    dc = raw_dc
                else:
                    last_dc[component] += raw_dc
                    dc = last_dc[component]

                block = [0] * 64
                block[0] = _clip(dc * MDEC_QUANT[0], -1024, 1023)

                scan_k = 0
                while True:
                    if pos >= word_count:
                        raise MdecError("truncated MDEC block coefficients")
                    word = words[pos]
                    pos += 1
                    if word == EOB_WORD:
                        break

                    run = (word >> 10) & 0x3F
                    level = _signed10(word & 0x3FF)
                    scan_k += run + 1
                    if scan_k >= 64:
                        raise MdecError(
                            "MDEC AC index overflow (k=%d)" % scan_k
                        )

                    if blk_q == 0:
                        # Hardware unquantized mode: raster order, no zigzag
                        # scan and no quantization scaling beyond x2.
                        block[scan_k] = _clip(level * 2, -1024, 1023)
                    else:
                        raster_pos = ZIGZAG[scan_k]
                        dequant = _trunc_div8(
                            level * MDEC_QUANT[raster_pos] * blk_q
                        )
                        block[raster_pos] = _clip(dequant, -1024, 1023)

                decoded[block_index] = _idct_8x8(block)

            cr_block, cb_block, y0, y1, y2, y3 = decoded

            for cy in range(8):
                cr_row = cr_plane[my * 8 + cy]
                cb_row = cb_plane[my * 8 + cy]
                cr_src = cr_block[cy]
                cb_src = cb_block[cy]
                base_x = mx * 8
                for cx in range(8):
                    cr_row[base_x + cx] = cr_src[cx]
                    cb_row[base_x + cx] = cb_src[cx]

            for offset_y, offset_x, source in (
                (0, 0, y0),
                (0, 8, y1),
                (8, 0, y2),
                (8, 8, y3),
            ):
                for yy in range(8):
                    dest_row = y_plane[my * 16 + offset_y + yy]
                    src_row = source[yy]
                    base_x = mx * 16 + offset_x
                    for xx in range(8):
                        dest_row[base_x + xx] = src_row[xx]

    # Any words left after the final macroblock must be DMA padding 0xFE00.
    for word in words[pos:]:
        if word != EOB_WORD:
            raise MdecError("unexpected non-padding trailing MDEC word 0x%04X" % word)

    rgb = bytearray(width * height * 3)
    out = 0
    for y in range(height):
        y_row = y_plane[y]
        cr_row = cr_plane[y >> 1]
        cb_row = cb_plane[y >> 1]
        for x in range(width):
            r, g, b = _color_rgb(y_row[x], cr_row[x >> 1], cb_row[x >> 1])
            rgb[out] = r
            rgb[out + 1] = g
            rgb[out + 2] = b
            out += 3

    return width, height, qscale, version, mb_count, bytes(rgb)


def parse(data: bytes) -> dict:
    """Parse a ``PSXMDEC0`` container and decode every MDEC frame.

    See ``README.md`` for the returned dictionary structure.  All malformed
    input raises :class:`MdecError`.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise MdecError("input must be bytes")
    buf = bytes(data)

    if len(buf) < 12 or buf[:8] != CONTAINER_MAGIC:
        raise MdecError("invalid PSXMDEC0 container header")

    flags, frame_count = struct.unpack_from("<HH", buf, 8)
    if flags != 0:
        raise MdecError("PSXMDEC0 flags field must be zero")
    if frame_count == 0:
        raise MdecError("PSXMDEC0 frame_count must be non-zero")

    frames = []
    whole_crc = zlib.crc32(b"") & 0xFFFFFFFF
    offset = 12

    for index in range(frame_count):
        if offset + 4 > len(buf):
            raise MdecError("truncated MDEC frame length prefix")
        pkt_size = struct.unpack_from("<I", buf, offset)[0]
        offset += 4

        if pkt_size < 12 or offset + pkt_size > len(buf):
            raise MdecError("MDEC frame packet extends past end of data")
        frame = buf[offset:offset + pkt_size]
        offset += pkt_size

        try:
            width, height, qscale, version, mb_count, rgb = _decode_frame(frame)
        except MdecError:
            raise
        except (struct.error, IndexError, ValueError, OverflowError) as exc:
            raise MdecError("failed to decode MDEC frame %d: %s" % (index, exc)) from exc

        frame_crc = zlib.crc32(rgb) & 0xFFFFFFFF
        whole_crc = zlib.crc32(rgb, whole_crc) & 0xFFFFFFFF

        frames.append({
            "index": index,
            "width": width,
            "height": height,
            "qscale": qscale,
            "version": version,
            "macroblocks": mb_count,
            "crc32": "%08x" % frame_crc,
        })

    if offset != len(buf):
        raise MdecError("trailing bytes after the last MDEC frame")

    return {
        "frame_count": frame_count,
        "frames": frames,
        "crc32": "%08x" % whole_crc,
    }

