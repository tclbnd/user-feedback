"""GPU RGTC (BC4 / BC5 / ATI2) 4x4 block texture decoder.

Implements the block decompression rules of the Khronos OpenGL 4.6 Core
Specification (RGTC compressed texture image tables):

* BC4 unsigned and BC4 signed single-channel 8-byte blocks;
* BC5 unsigned / signed two-channel blocks decoded as two independent
  BC4 blocks (red then green);
* the 8-entry interpolated palette (endpoint0 > endpoint1) and the 6-entry
  palette (endpoint0 <= endpoint1, with the 0 / 255 or -1 / +1 escape
  values for indices 6 and 7);
* exact signed-normalized interpolation in the floating-point [-1.0, 1.0]
  domain, with the reserved SNORM byte -128 remapped to -127;
* tangent-space unit-normal Z reconstruction for BC5 normal maps,
  z = sqrt(max(0, 1 - r*r - g*g)) with z >= 0;
* block-grid cropping for image dimensions that are not multiples of 4.
"""
import math
import struct
import zlib


class RgtcError(ValueError):
    pass


# format code -> (name, signed, channel count)
FORMATS = {
    1: ("BC4U", False, 1),
    2: ("BC4S", True, 1),
    3: ("BC5U", False, 2),
    4: ("BC5S", True, 2),
}

MAGIC = b"RGTCIMG0"
HEADER_SIZE = 20
BLOCK_SIZE = 8
BLOCK_PIXELS = 4


def _trunc_div(num, den):
    """Integer division truncated toward zero (GLSL-style int / int)."""
    quotient = abs(num) // abs(den)
    return quotient if (num < 0) == (den < 0) else -quotient


def _snorm_endpoint(byte):
    """Decode one signed BC4 endpoint byte to a normalized float.

    The reserved SNORM byte -128 is treated as -127 per the OpenGL 4.6
    RGTC rules (the SNORM data type only defines -127 through 127).
    """
    value = byte - 256 if byte >= 128 else byte
    if value == -128:
        value = -127
    return value / 127.0


def _snorm_to_u8(value):
    """Map a normalized float in [-1.0, 1.0] to uint8 [0, 255].

    Uses standard nearest-integer rounding; values at or beyond the range
    ends clamp to the extreme bytes.
    """
    if value <= -1.0:
        return 0
    if value >= 1.0:
        return 255
    return int(math.floor((value + 1.0) * 127.5 + 0.5))


def _unorm_to_float(byte):
    """Decode one unsigned BC4 endpoint byte to a normalized float."""
    return byte / 255.0


def _unorm_to_u8(value):
    """Map a normalized float in [0.0, 1.0] to uint8 [0, 255]."""
    if value <= 0.0:
        return 0
    if value >= 1.0:
        return 255
    return int(math.floor(value * 255.0 + 0.5))


def _decode_block_unsigned(block):
    """Decode one BC4 unsigned 8-byte block to 16 uint8 texels.

    Palette weights follow the OpenGL 4.6 RGTC table; interpolated entries
    are integer values rounded toward zero, not Python banker's rounding.
    """
    red0, red1 = block[0], block[1]
    if red0 > red1:
        palette = [
            red0,
            red1,
            _trunc_div(6 * red0 + red1, 7),
            _trunc_div(5 * red0 + 2 * red1, 7),
            _trunc_div(4 * red0 + 3 * red1, 7),
            _trunc_div(3 * red0 + 4 * red1, 7),
            _trunc_div(2 * red0 + 5 * red1, 7),
            _trunc_div(red0 + 6 * red1, 7),
        ]
    else:
        palette = [
            red0,
            red1,
            _trunc_div(4 * red0 + red1, 5),
            _trunc_div(3 * red0 + 2 * red1, 5),
            _trunc_div(2 * red0 + 3 * red1, 5),
            _trunc_div(red0 + 4 * red1, 5),
            0,
            255,
        ]

    bits = int.from_bytes(block[2:8], "little")
    return [palette[(bits >> (3 * i)) & 0x07] for i in range(16)]


def _decode_block_signed(block):
    """Decode one BC4 signed 8-byte block to 16 normalized float texels.

    Endpoint bytes are interpreted as signed 8-bit values (-128 remapped to
    -127) and the GL weights are applied through exact linear interpolation
    in the SNORM floating-point domain, matching the OpenGL 4.6 signed RGTC
    block table. Indices 6 and 7 of the 6-entry palette yield -1.0 and 1.0.
    """
    raw0 = block[0] - 256 if block[0] >= 128 else block[0]
    raw1 = block[1] - 256 if block[1] >= 128 else block[1]
    r0 = _snorm_endpoint(block[0])
    r1 = _snorm_endpoint(block[1])

    if raw0 > raw1:
        palette = [
            r0,
            r1,
            (6 * r0 + r1) / 7.0,
            (5 * r0 + 2 * r1) / 7.0,
            (4 * r0 + 3 * r1) / 7.0,
            (3 * r0 + 4 * r1) / 7.0,
            (2 * r0 + 5 * r1) / 7.0,
            (r0 + 6 * r1) / 7.0,
        ]
    else:
        palette = [
            r0,
            r1,
            (4 * r0 + r1) / 5.0,
            (3 * r0 + 2 * r1) / 5.0,
            (2 * r0 + 3 * r1) / 5.0,
            (r0 + 4 * r1) / 5.0,
            -1.0,
            1.0,
        ]

    bits = int.from_bytes(block[2:8], "little")
    return [palette[(bits >> (3 * i)) & 0x07] for i in range(16)]


def parse(data: bytes) -> dict:
    """Parse an RGTCIMG0 container and decode its full block grid."""
    if not isinstance(data, (bytes, bytearray)):
        raise RgtcError("input must be bytes-like")
    buf = bytes(data)

    if len(buf) < HEADER_SIZE or buf[0:8] != MAGIC:
        raise RgtcError("invalid RGTCIMG0 header")

    width, height, fmt_code, flags = struct.unpack_from("<IIHH", buf, 8)
    if width == 0 or height == 0:
        raise RgtcError("image dimensions must be non-zero")
    if fmt_code not in FORMATS:
        raise RgtcError(f"unsupported RGTC format code: {fmt_code}")
    if flags not in (0, 1):
        raise RgtcError(f"unsupported RGTC flags: {flags}")

    fmt_name, signed, ch_count = FORMATS[fmt_code]
    if flags == 1 and ch_count != 2:
        raise RgtcError("normal-map Z reconstruction is only valid for BC5")

    blocks_x = (width + BLOCK_PIXELS - 1) // BLOCK_PIXELS
    blocks_y = (height + BLOCK_PIXELS - 1) // BLOCK_PIXELS
    payload_stride = BLOCK_SIZE * ch_count
    needed = HEADER_SIZE + blocks_x * blocks_y * payload_stride
    # Trailing bytes past the declared block grid are ignored, but a
    # payload shorter than the declared grid is a truncation error.
    if len(buf) < needed:
        raise RgtcError("truncated RGTC block payload")

    channels = 3 if ch_count == 2 else 1
    padded_w = blocks_x * BLOCK_PIXELS
    padded_h = blocks_y * BLOCK_PIXELS
    grid = bytearray(padded_w * padded_h * channels)

    offset = HEADER_SIZE
    for by in range(blocks_y):
        for bx in range(blocks_x):
            if ch_count == 1:
                if signed:
                    decoded = [_snorm_to_u8(v)
                               for v in _decode_block_signed(
                                   buf[offset:offset + 8])]
                else:
                    decoded = _decode_block_unsigned(
                        buf[offset:offset + 8])
                offset += 8
                for py in range(4):
                    row_base = (by * 4 + py) * padded_w
                    for px in range(4):
                        grid[row_base + bx * 4 + px] = decoded[py * 4 + px]
            else:
                if signed:
                    red = _decode_block_signed(buf[offset:offset + 8])
                    green = _decode_block_signed(
                        buf[offset + 8:offset + 16])
                else:
                    red = [_unorm_to_float(v) for v in
                           _decode_block_unsigned(buf[offset:offset + 8])]
                    green = [_unorm_to_float(v) for v in
                             _decode_block_unsigned(
                                 buf[offset + 8:offset + 16])]
                offset += 16
                for py in range(4):
                    row_base = (by * 4 + py) * padded_w
                    for px in range(4):
                        idx = py * 4 + px
                        r = red[idx]
                        g = green[idx]
                        dst = (row_base + bx * 4 + px) * 3
                        if signed:
                            grid[dst] = _snorm_to_u8(r)
                            grid[dst + 1] = _snorm_to_u8(g)
                        else:
                            grid[dst] = _unorm_to_u8(r)
                            grid[dst + 1] = _unorm_to_u8(g)
                        if flags == 1:
                            # Reconstruct the tangent-space unit normal Z;
                            # clamp guards round-off and guarantees z >= 0.
                            z = math.sqrt(max(0.0, 1.0 - r * r - g * g))
                            grid[dst + 2] = (
                                _snorm_to_u8(z) if signed
                                else _unorm_to_u8(z))
                        else:
                            grid[dst + 2] = 0

    # Crop the padded block grid back to the declared image dimensions,
    # copying row by row so padded edge columns never leak into the output
    # (the old flat slice misplaced edge pixels for non-multiple-of-4 sizes).
    row_bytes = width * channels
    output = bytearray(width * height * channels)
    for row in range(height):
        src = row * padded_w * channels
        output[row * row_bytes:row * row_bytes + row_bytes] = \
            grid[src:src + row_bytes]
    out = bytes(output)

    if ch_count == 1:
        first_row = list(out[:min(8, width)])
    else:
        first_row = [list(out[i * 3:i * 3 + 3])
                     for i in range(min(8, width))]

    return {
        "format": fmt_name,
        "signed": signed,
        "width": width,
        "height": height,
        "blocks_x": blocks_x,
        "blocks_y": blocks_y,
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(out) & 0xFFFFFFFF:08x}",
    }
