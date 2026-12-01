"""MAKI02 (.mag) indexed-color image parser and baseline decoder."""
import struct
import zlib

DELTA_X = (0, 1, 2, 4, 0, 1, 0, 1, 2, 0, 1, 2, 0, 1, 2, 0)
DELTA_Y = (0, 0, 0, 0, 1, 1, 2, 2, 2, 4, 4, 4, 8, 8, 8, 16)


class MakiError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MakiError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 42 or buf[:8] != b"MAKI02  ":
        raise MakiError("invalid MAKI02 signature")

    pos_1a = buf.find(0x1A, 8)
    if pos_1a < 0:
        raise MakiError("missing 0x1A comment terminator")
    comment = buf[8:pos_1a].decode("latin-1").strip("\x00\r\n ")

    header_pos = pos_1a + 1
    if header_pos + 32 > len(buf):
        raise MakiError("truncated header")

    (
        _hdr_top,
        _machine_code,
        _machine_flags,
        screen_mode,
        x1,
        y1,
        x2,
        y2,
        flag_a_rel,
        flag_b_rel,
        _flag_b_size,
        pixel_rel,
        _pixel_size,
    ) = struct.unpack_from("<BBBBHHHHIIIII", buf, header_pos)

    aspect_200 = bool(screen_mode & 0x01)
    bpp = 4
    colors = 16
    width = max(1, x2 - x1)
    height = max(1, y2 - y1)
    rowspan = ((width * bpp + 31) // 32) * 4

    pal_off = header_pos + 32
    palette = [
        (buf[pal_off + 3 * i], buf[pal_off + 3 * i + 1], buf[pal_off + 3 * i + 2])
        if pal_off + 3 * i + 3 <= len(buf)
        else (0, 0, 0)
        for i in range(colors)
    ]

    slots = rowspan // 4
    action_line = bytearray(slots)
    unc = bytearray()
    a_pos = header_pos + flag_a_rel
    b_pos = header_pos + flag_b_rel
    p_pos = header_pos + pixel_rel
    a_bit = -1
    a_byte = 0

    for _y in range(height):
        for sx in range(slots):
            if a_bit < 0:
                a_byte = buf[a_pos] if a_pos < len(buf) else 0
                a_pos += 1
                a_bit = 7
            flag_bit = (a_byte >> a_bit) & 1
            a_bit -= 1
            if flag_bit:
                action_line[sx] = buf[b_pos] if b_pos < len(buf) else 0
                b_pos += 1
            act = action_line[sx]
            for dcode in (act >> 4, act & 0x0F):
                if dcode == 0:
                    w0 = buf[p_pos] if p_pos < len(buf) else 0
                    w1 = buf[p_pos + 1] if p_pos + 1 < len(buf) else 0
                    unc.append(w0)
                    unc.append(w1)
                    p_pos += 2
                else:
                    src = len(unc) - rowspan * DELTA_Y[dcode] - 2 * DELTA_X[dcode]
                    if src >= 0:
                        unc.append(unc[src])
                        unc.append(unc[src + 1])
                    else:
                        unc.extend(b"\x00\x00")

    rgb = bytearray()
    first_row: list[list[int]] = []
    for y in range(height):
        row_start = y * rowspan
        for x in range(width):
            bval = unc[row_start + (x >> 1)]
            idx = (bval >> 4) if (x & 1) == 0 else (bval & 0x0F)
            r, g, b = palette[idx]
            rgb.extend((r, g, b))
            if y == 0 and x < 8:
                first_row.append([r, g, b])

    return {
        "width": width,
        "height": height,
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "bpp": bpp,
        "colors": colors,
        "aspect_200": aspect_200,
        "comment": comment,
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}",
    }
