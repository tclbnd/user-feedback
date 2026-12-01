"""Auravision AURA2 container parser and 4-bit delta-table YUV422 decoder."""
import struct
import zlib


class Aura2Error(ValueError):
    pass


def _clip_u8(v: int) -> int:
    if v < 0:
        return 0
    if v > 255:
        return 255
    return v


def _yuv_to_rgb(y: int, u: int, v: int) -> tuple[int, int, int]:
    c = y - 16
    d = u - 128
    e = v - 128
    r = _clip_u8((298 * c + 409 * e + 128) >> 8)
    g = _clip_u8((298 * c - 100 * d - 208 * e + 128) >> 8)
    b = _clip_u8((298 * c + 516 * d + 128) >> 8)
    return r, g, b


def _decode_frame(pkt: bytes, width: int, height: int) -> bytes:
    if len(pkt) < 48 + width * height:
        raise Aura2Error("truncated AURA2 frame")

    delta_table = pkt[:16]
    rgb = bytearray(width * height * 3)
    src = 48
    dst = 0
    pairs_per_row = width >> 1

    for _ in range(height):
        b0 = pkt[src]
        b1 = pkt[src + 1]
        src += 2
        u = b0 & 0xF0
        y0 = b0 & 0x0F
        v = b1 & 0xF0
        y1 = (b1 & 0x0F) << 4

        r0, g0, bl0 = _yuv_to_rgb(y0, u, v)
        r1, g1, bl1 = _yuv_to_rgb(y1, u, v)
        rgb[dst : dst + 6] = bytes((r0, g0, bl0, r1, g1, bl1))
        dst += 6

        for _ in range(1, pairs_per_row):
            b0 = pkt[src]
            b1 = pkt[src + 1]
            src += 2
            u = _clip_u8(u + delta_table[b0 >> 4])
            y0 = _clip_u8(y1 + delta_table[b0 & 0x0F])
            v = _clip_u8(v + delta_table[b1 >> 4])
            y1 = _clip_u8(y0 + delta_table[b1 & 0x0F])

            r0, g0, bl0 = _yuv_to_rgb(y0, u, v)
            r1, g1, bl1 = _yuv_to_rgb(y1, u, v)
            rgb[dst : dst + 6] = bytes((r0, g0, bl0, r1, g1, bl1))
            dst += 6

    return bytes(rgb)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Aura2Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"AURA2PK0":
        raise Aura2Error("invalid AURA2PK0 header")

    width, height, _flags, frame_count = struct.unpack_from("<HHHH", buf, 8)
    if width == 0 or height == 0 or (width & 1):
        raise Aura2Error("invalid frame dimensions")

    pos = 16
    frames = []
    stream_crc = 0

    for idx in range(frame_count):
        if pos + 4 > len(buf):
            raise Aura2Error("truncated frame length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise Aura2Error("truncated frame payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        rgb = _decode_frame(pkt, width, height)
        fcrc = zlib.crc32(rgb) & 0xFFFFFFFF
        stream_crc = zlib.crc32(rgb, stream_crc) & 0xFFFFFFFF
        frames.append({
            "index": idx,
            "width": width,
            "height": height,
            "crc32": f"{fcrc:08x}",
        })

    return {
        "width": width,
        "height": height,
        "frame_count": frame_count,
        "frames": frames,
        "crc32": f"{stream_crc:08x}",
    }
