"""Brooktree 12-bit YUV 4:1:1 (y41p) uncompressed video decoder."""
import struct
import zlib


class Y41pError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Y41pError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"Y41P":
        raise Y41pError("missing Y41P container header")
    width, height, num_frames, reserved = struct.unpack_from("<HHHH", buf, 4)
    if width == 0 or height == 0:
        raise Y41pError("invalid dimensions")
    pos = 12
    cw = (width + 3) // 4
    all_y, all_u, all_v = bytearray(), bytearray(), bytearray()
    first_y = []
    for _ in range(num_frames):
        fsize = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + fsize]
        pos += fsize
        off = 0
        fy, fu, fv = bytearray(), bytearray(), bytearray()
        for _y in range(height):
            for _g in range(width // 8):
                b = pkt[off : off + 12]
                off += 12
                fy.extend(b[:8])
                fu.extend((b[8], b[9]))
                fv.extend((b[10], b[11]))
        if not first_y:
            first_y = list(fy[: min(8, width)])
        all_y.extend(fy); all_u.extend(fu); all_v.extend(fv)
    planes = bytes(all_y) + bytes(all_u) + bytes(all_v)
    return {
        "width": width,
        "height": height,
        "aligned_width": width,
        "chroma_width": cw,
        "frames": num_frames,
        "first_y": first_y,
        "y_crc32": f"{zlib.crc32(all_y) & 0xFFFFFFFF:08x}",
        "u_crc32": f"{zlib.crc32(all_u) & 0xFFFFFFFF:08x}",
        "v_crc32": f"{zlib.crc32(all_v) & 0xFFFFFFFF:08x}",
        "crc32": f"{zlib.crc32(planes) & 0xFFFFFFFF:08x}",
    }
