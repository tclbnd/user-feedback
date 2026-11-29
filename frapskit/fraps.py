"""Fraps FPS1 (.fraps): lossless game capture video decoder."""
import struct
import zlib

MAGIC = b"FRAPS000"
FPS_TAG = b"FPSx"


class FrapsError(ValueError):
    pass


def _build_huff_tree(counts):
    nodes = [{"sym": i, "count": counts[i], "n0": -2} for i in range(256)]
    nodes.sort(key=lambda nd: (nd["count"], nd["sym"]))
    nodes.extend({"sym": -1, "count": 0, "n0": -2} for _ in range(256))
    cur = 256
    for i in range(0, 510, 2):
        cc = nodes[i]["count"] + nodes[i + 1]["count"]
        j = cur
        while j > i + 2:
            if cc >= nodes[j - 1]["count"]:
                break
            nodes[j] = nodes[j - 1]
            j -= 1
        nodes[j] = {"sym": -1, "count": cc, "n0": i}
        cur += 1
    pairs = []

    def walk(idx, depth):
        nd = nodes[idx]
        if nd["sym"] != -1:
            pairs.append((depth, nd["sym"]))
        else:
            walk(nd["n0"], depth + 1)
            walk(nd["n0"] + 1, depth + 1)

    walk(510, 0)
    trie = {}
    code = 0
    for length, sym in pairs:
        raw = code >> (32 - length)
        cur_node = trie
        for b in range(length - 1, -1, -1):
            bit = (raw >> b) & 1
            if b == 0:
                cur_node[bit] = sym
            else:
                cur_node = cur_node.setdefault(bit, {})
        code += 1 << (32 - length)
    return trie


def _decode_plane_v2(src, w, h):
    if len(src) < 1024:
        raise FrapsError("Fraps plane too short")
    counts = struct.unpack_from("<256I", src, 0)
    trie = _build_huff_tree(counts)
    body = src[1024:]
    total_bits = len(body) * 8
    bitpos = 0
    out = bytearray(w * h)
    for row in range(h):
        base = row * w
        for col in range(w):
            node = trie
            while isinstance(node, dict):
                if bitpos >= total_bits:
                    raise FrapsError("truncated bitstream")
                bit = (body[bitpos >> 3] >> (7 - (bitpos & 7))) & 1
                bitpos += 1
                node = node[bit]
            val = node
            if row:
                val = (val + out[base - w + col]) & 0xFF
            out[base + col] = val
    return out


def decode_frame(pkt, width, height):
    if len(pkt) < 4:
        raise FrapsError("Fraps packet too short")
    header = struct.unpack_from("<I", pkt, 0)[0]
    version = header & 0xFF
    if version > 5:
        raise FrapsError("unsupported Fraps version")
    body = pkt[4:]

    if version == 1:
        if len(body) != width * height * 3:
            raise FrapsError("invalid Fraps v1 size")
        return {"ok": True, "emitted": True, "version": 1, "fmt": "bgr24", "crc32": "%08x" % zlib.crc32(body)}
    if version == 0:
        raise FrapsError("Fraps v0 is not supported")
    if len(body) < 16 or body[:4] != FPS_TAG:
        raise FrapsError("invalid Fraps v2+ header")
    offs = [struct.unpack_from("<I", body, 4 + i * 4)[0] for i in range(3)] + [len(body)]
    if version in (2, 4):
        y = _decode_plane_v2(body[offs[0]:offs[1]], width, height)
        u = _decode_plane_v2(body[offs[1]:offs[2]], width // 2, height // 2)
        v = _decode_plane_v2(body[offs[2]:offs[3]], width // 2, height // 2)
        return {"ok": True, "emitted": True, "version": version, "fmt": "yuv420",
                "crc32": "%08x" % zlib.crc32(bytes(y) + bytes(u) + bytes(v))}
    p0 = _decode_plane_v2(body[offs[0]:offs[1]], width, height)
    p1 = _decode_plane_v2(body[offs[1]:offs[2]], width, height)
    p2 = _decode_plane_v2(body[offs[2]:offs[3]], width, height)
    out = bytearray(width * height * 3)
    for i in range(width * height):
        out[i * 3] = p0[i]
        out[i * 3 + 1] = p1[i]
        out[i * 3 + 2] = p2[i]
    return {"ok": True, "emitted": True, "version": version, "fmt": "bgr24", "crc32": "%08x" % zlib.crc32(out)}


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise FrapsError("not a Fraps stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if not width or not height:
        raise FrapsError("invalid dimensions")
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise FrapsError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise FrapsError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height))
        except FrapsError:
            frames.append({"ok": False, "emitted": False, "version": None, "fmt": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
