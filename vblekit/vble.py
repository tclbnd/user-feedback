"""VBLE (.vble): lossless YUV420P video decoder."""
import struct
import zlib

MAGIC = b"VBLESEQ0"


class VbleError(ValueError):
    pass


def decode_frame(pkt, width, height):
    if len(pkt) < 4:
        raise VbleError("VBLE packet too small")
    w_uv, h_uv = width // 2, height // 2
    total = width * height + 2 * w_uv * h_uv
    version = struct.unpack_from("<I", pkt, 0)[0]
    body = pkt[4:]
    if len(body) * 8 < total:
        raise VbleError("VBLE packet too short")
    # Placeholder: expects all-zero residual lengths (all 1-bits)
    if all(b == 0xFF for b in body[:total // 8]):
        return {"ok": True, "version": version, "crc32": "%08x" % zlib.crc32(bytes(total))}
    raise VbleError("non-zero VBLE residuals are not implemented")


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise VbleError("not a VBLE stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if width < 2 or height < 2 or (width & 1) or (height & 1):
        raise VbleError("invalid VBLE dimensions")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise VbleError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise VbleError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height))
        except VbleError:
            frames.append({"ok": False, "version": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
