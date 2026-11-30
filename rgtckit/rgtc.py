"""GPU RGTC (BC4 / BC5 / ATI2) 4x4 block texture decoder."""
import struct
import zlib


class RgtcError(ValueError):
    pass


FORMATS = {
    1: ("BC4U", False, 1),
    2: ("BC4S", True, 1),
    3: ("BC5U", False, 2),
    4: ("BC5S", True, 2),
}


def _decode_block_u8(block: bytes) -> list:
    e0, e1 = block[0], block[1]
    pal = [
        e0,
        e1,
        round((6 * e0 + 1 * e1) / 7),
        round((5 * e0 + 2 * e1) / 7),
        round((4 * e0 + 3 * e1) / 7),
        round((3 * e0 + 4 * e1) / 7),
        round((2 * e0 + 5 * e1) / 7),
        round((1 * e0 + 6 * e1) / 7),
    ]
    bits = int.from_bytes(block[2:8], "little")
    return [pal[(bits >> (3 * i)) & 0x07] for i in range(16)]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise RgtcError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 20 or buf[0:8] != b"RGTCIMG0":
        raise RgtcError("invalid RGTCIMG0 header")

    width, height, fmt_code, _flags = struct.unpack_from("<IIHH", buf, 8)
    if width <= 0 or height <= 0:
        raise RgtcError("invalid image dimensions")
    if fmt_code not in FORMATS:
        raise RgtcError(f"unsupported RGTC format code: {fmt_code}")

    fmt_name, signed, ch_count = FORMATS[fmt_code]
    blocks_x = (width + 3) // 4
    blocks_y = (height + 3) // 4
    block_bytes = 8 * ch_count
    need = 20 + blocks_x * blocks_y * block_bytes
    if len(buf) < need:
        raise RgtcError("truncated RGTC block payload")

    pad_w = blocks_x * 4
    pad_h = blocks_y * 4
    if ch_count == 1:
        grid = bytearray(pad_w * pad_h)
    else:
        grid = bytearray(pad_w * pad_h * 3)

    off = 20
    for by in range(blocks_y):
        for bx in range(blocks_x):
            if ch_count == 1:
                c0 = _decode_block_u8(buf[off : off + 8])
                off += 8
                for py in range(4):
                    row_base = (by * 4 + py) * pad_w
                    for px in range(4):
                        grid[row_base + bx * 4 + px] = c0[py * 4 + px]
            else:
                r_blk = _decode_block_u8(buf[off : off + 8])
                g_blk = _decode_block_u8(buf[off + 8 : off + 16])
                off += 16
                for py in range(4):
                    row_base = (by * 4 + py) * pad_w
                    for px in range(4):
                        dst = (row_base + bx * 4 + px) * 3
                        idx = py * 4 + px
                        grid[dst] = r_blk[idx]
                        grid[dst + 1] = g_blk[idx]
                        grid[dst + 2] = 0

    if ch_count == 1:
        out = bytes(grid[: width * height])
        first_row = list(out[: min(8, width)])
    else:
        out = bytes(grid[: width * height * 3])
        first_row = [list(out[i * 3 : i * 3 + 3]) for i in range(min(8, width))]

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
