"""Broadcast 10-bit 4:2:2 v210 uncompressed video decoder."""
import struct
import zlib


class V210Error(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise V210Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:4] != b"V210":
        raise V210Error("missing V210 container header")
    fourcc = buf[4:8].decode("latin1")
    width, height, custom_stride, num_frames = struct.unpack_from("<HHhH", buf, 8)
    if width <= 0 or height <= 0:
        raise V210Error("invalid dimensions")
    if width % 48 != 0 or custom_stride != 0 or fourcc != "v210":
        raise V210Error("only 48-pixel aligned standard v210 frames are supported yet")
    stride = (width * 8) // 3
    pos = 16
    all_y = bytearray()
    all_u = bytearray()
    all_v = bytearray()
    first_y = []
    for _ in range(num_frames):
        fsize = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + fsize]
        pos += fsize
        fy, fu, fv = [], [], []
        for r in range(height):
            off = r * stride
            for x in range(0, width, 6):
                w0, w1, w2, w3 = struct.unpack_from("<IIII", pkt, off + (x // 6) * 16)
                fu.append(w0 & 0x3FF); fy.append((w0 >> 10) & 0x3FF); fv.append((w0 >> 20) & 0x3FF)
                fy.append(w1 & 0x3FF); fu.append((w1 >> 10) & 0x3FF); fy.append((w1 >> 20) & 0x3FF)
                fv.append(w2 & 0x3FF); fy.append((w2 >> 10) & 0x3FF); fu.append((w2 >> 20) & 0x3FF)
                fy.append(w3 & 0x3FF); fv.append((w3 >> 10) & 0x3FF); fy.append((w3 >> 20) & 0x3FF)
        if not first_y:
            first_y = fy[:8]
        all_y.extend(struct.pack(f"<{len(fy)}H", *fy))
        all_u.extend(struct.pack(f"<{len(fu)}H", *fu))
        all_v.extend(struct.pack(f"<{len(fv)}H", *fv))
    planes = bytes(all_y) + bytes(all_u) + bytes(all_v)
    return {
        "fourcc": fourcc,
        "width": width,
        "height": height,
        "frames": num_frames,
        "strides": [stride] * num_frames,
        "info_skipped": 0,
        "first_y": first_y,
        "y_crc32": f"{zlib.crc32(all_y) & 0xFFFFFFFF:08x}",
        "u_crc32": f"{zlib.crc32(all_u) & 0xFFFFFFFF:08x}",
        "v_crc32": f"{zlib.crc32(all_v) & 0xFFFFFFFF:08x}",
        "crc32": f"{zlib.crc32(planes) & 0xFFFFFFFF:08x}",
    }
