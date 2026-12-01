"""ATI VCR1 video streams (.vcr1): YUV410P nibble-delta decoder."""
import struct
import zlib

MAGIC = b"VCR1SEQ0"


class VcrError(ValueError):
    pass


def decode_frame(pkt, w, h):
    # Packet layout: 16 reserved bytes, 16-byte nibble delta table, then per
    # row group: 4 line-start offsets every 4th row, then 4-byte blocks.
    # Rows with (y & 3) == 0 use [Cb, Cr, Y01, Y23] blocks; other rows pack
    # 8 luma nibbles as [Y01, Y23, Y45, Y67].  Each line's accumulator is
    # pre-charged with offset - delta[first nibble] so the leftmost pixel
    # lands exactly on the line-start offset.
    need = 32 + h + (w * h * 5) // 8
    if len(pkt) < need:
        raise VcrError("VCR1 packet too small")
    delta = list(pkt[16:32])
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
            off = offsets[0] - delta[pkt[p + 2] & 0xF]
            for x in range(0, w, 4):
                b0, b1, b2, b3 = pkt[p], pkt[p + 1], pkt[p + 2], pkt[p + 3]
                p += 4
                off += delta[b2 & 0xF]
                y_plane[yo + x] = off & 0xFF
                off += delta[b2 >> 4]
                y_plane[yo + x + 1] = off & 0xFF
                off += delta[b3 & 0xF]
                y_plane[yo + x + 2] = off & 0xFF
                off += delta[b3 >> 4]
                y_plane[yo + x + 3] = off & 0xFF
                u_plane[co + (x >> 2)] = b0
                v_plane[co + (x >> 2)] = b1
        else:
            off = offsets[y & 3] - delta[pkt[p] & 0xF]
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
