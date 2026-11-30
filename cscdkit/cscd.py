"""CamStudio video (.cscd): screen capture decoder."""
import struct
import zlib

MAGIC = b"CSCDSEQ0"


class CscdError(ValueError):
    pass


def decode_frame(pkt, width, height, bpp, pic):
    if len(pkt) < 2:
        raise CscdError("coded frame too small")
    comp = bpp // 8
    linelen = width * comp
    flags = pkt[0]
    mode = (flags >> 1) & 7
    if mode != 1:
        raise CscdError("only zlib compression is supported")
    try:
        raw = zlib.decompress(pkt[2:])
    except zlib.error as exc:
        raise CscdError("zlib decompression failed") from exc
    if len(raw) != linelen * height:
        raise CscdError("decoded size mismatch")
    is_key = bool(flags & 1)
    if is_key:
        pic[:] = raw
    else:
        for i in range(len(pic)):
            pic[i] ^= raw[i]
    return {"ok": True, "keyframe": is_key, "mode": "zlib", "crc32": "%08x" % zlib.crc32(pic)}


def parse(data):
    if len(data) < 15 or data[:8] != MAGIC:
        raise CscdError("not a CSCD stream")
    width, height, bpp, count = struct.unpack_from("<HHBH", data, 8)
    if not width or not height or bpp not in (16, 24, 32):
        raise CscdError("invalid CSCD header")
    pic = bytearray(width * height * (bpp // 8))
    pos = 15
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise CscdError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise CscdError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height, bpp, pic))
        except CscdError:
            frames.append({"ok": False, "keyframe": False, "mode": None, "crc32": None})
    return {"width": width, "height": height, "bpp": bpp, "frames": frames}
