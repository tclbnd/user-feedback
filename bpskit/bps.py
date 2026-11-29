"""QuickTime 8BPS (.8bps): planar RGB/RGBA PackBits image decoder."""
import struct
import zlib

MAGIC = b"8BPSIMG0"


class BpsError(ValueError):
    pass


def parse(data):
    if len(data) < 13 or data[:8] != MAGIC:
        raise BpsError("not an 8BPS image")
    width, height, bpp = struct.unpack_from("<HHB", data, 8)
    if not width or not height:
        raise BpsError("invalid 8BPS dimensions")
    if bpp == 8:
        planes = 1
    elif bpp == 24:
        planes = 3
    elif bpp == 32:
        planes = 4
    else:
        raise BpsError("unsupported 8BPS depth")

    buf = data[13:]
    buf_size = len(buf)
    if buf_size < planes * height * 2:
        raise BpsError("8BPS payload too small")

    out_planes = [bytearray(width * height) for _ in range(planes)]
    dp = planes * height * 2

    for p in range(planes):
        lp = p * height * 2
        dst_plane = out_planes[p]
        for row in range(height):
            dlen = struct.unpack_from(">H", buf, lp + row * 2)[0]
            pix = row * width
            pix_end = pix + width
            end_dp = dp + dlen
            if end_dp > buf_size:
                raise BpsError("truncated row payload")
            while dp < end_dp:
                code = buf[dp]
                dp += 1
                if code <= 127:
                    count = code + 1
                    if dp + count > end_dp or pix + count > pix_end:
                        raise BpsError("literal run out of range")
                    dst_plane[pix:pix + count] = buf[dp:dp + count]
                    pix += count
                    dp += count
                elif code == 128:
                    continue
                else:
                    count = 257 - code
                    if dp >= end_dp or pix + count > pix_end:
                        raise BpsError("repeat run out of range")
                    val = buf[dp]
                    dp += 1
                    dst_plane[pix:pix + count] = bytes([val]) * count
                    pix += count

    blob = b"".join(bytes(pl) for pl in out_planes)
    return {
        "width": width,
        "height": height,
        "bpp": bpp,
        "planes": planes,
        "plane_crcs": ["%08x" % zlib.crc32(pl) for pl in out_planes],
        "picture_crc32": "%08x" % zlib.crc32(blob),
    }
