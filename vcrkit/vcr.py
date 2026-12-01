"""ATI VCR1 video streams (.vcr1): YUV410P nibble-delta decoder."""
import struct
import zlib

MAGIC = b"VCR1SEQ0"


class VcrError(ValueError):
    pass


def decode_frame(pkt, w, h):
    need = 32 + h + (w * h * 5) // 8
    if len(pkt) < need:
        raise VcrError("VCR1 packet too small")
    delta = list(pkt[:16])
    p = 32
    y_plane = bytearray(w * h)
    u_plane = bytearray((w // 4) * (h // 4))
    v_plane = bytearray((w // 4) * (h // 4))
    offsets = [0, 0, 0, 0]
    cw = w // 4
    for y in range(h):
        yo = y * w
        if (y & 3) == 0:
            offsets = [pkt[p], pkt[p + 1], pkt[p + 2], pkt[p + 3]]
            p += 4
            co = (y >> 2) * cw
            off = offsets[0]
            for x in range(0, w, 4):
                b0, b1, b2, b3 = pkt[p], pkt[p + 1], pkt[p + 2], pkt[p + 3]
                p += 4
                off += delta[b0 & 0xF]
                y_plane[yo + x] = off & 0xFF
                off += delta[b0 >> 4]
                y_plane[yo + x + 1] = off & 0xFF
                off += delta[b2 & 0xF]
                y_plane[yo + x + 2] = off & 0xFF
                off += delta[b2 >> 4]
                y_plane[yo + x + 3] = off & 0xFF
                u_plane[co + (x >> 2)] = b1
                v_plane[co + (x >> 2)] = b3
        else:
            off = offsets[y & 3]
            for x in range(0, w, 8):
                b0, b1, b2, b3 = pkt[p], pkt[p + 1], pkt[p + 2], pkt[p + 3]
                p += 4
                for idx, byte in enumerate((b0, b1, b2, b3)):
                    off += delta[byte & 0xF]
                    y_plane[yo + x + 2 * idx] = off & 0xFF
                    off += delta[byte >> 4]
                    y_plane[yo + x + 2 * idx + 1] = off & 0xFF
    return bytes(y_plane) + bytes(u_plane) + bytes(v_plane)


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise VcrError("not a VCR1 stream")
    w, h, count = struct.unpack_from("<HHH", data, 8)
    if not w or not h or (w % 8) or (h % 4):
        raise VcrError("width must be multiple of 8 and height multiple of 4")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise VcrError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise VcrError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            yuv = decode_frame(pkt, w, h)
            frames.append({"ok": True, "crc32": "%08x" % zlib.crc32(yuv)})
        except VcrError:
            frames.append({"ok": False, "crc32": None})
    return {"width": w, "height": h, "frames": frames}
