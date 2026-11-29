"""Fraps FPS1 (.fraps): lossless game capture video decoder.

Supports container versions 0 through 5:

* v0 - reordered planar YUV 4:2:0 (macroblock packed, chroma interleaved)
* v1 - raw PAL8 index bytes
* v2/v4 - Huffman coded planar YUV 4:2:0
* v3/v5 - Huffman coded pseudo-YUV BGR24 (stored bottom up; B and R are
  coded as differences against the green plane)

Frame header flag bits:

* bit 30 (0x40000000) - 8 byte extended header; four extra bytes sit
  between the frame header and the payload
* bit 31 (0x80000000) - repeat frame, nothing new is emitted
* an 8 byte packet without other payload is a frame skip
"""
import struct
import zlib

MAGIC = b"FRAPS000"
FPS_TAG = b"FPSx"

FLAG_EXTENDED = 0x40000000  # bit 30: 4 extra header bytes follow
FLAG_REPEAT = 0x80000000    # bit 31: repeat the previously decoded frame
SKIP_FRAME_SIZE = 8         # an 8 byte packet is a skipped frame
CHROMA_BIAS = 128           # first chroma row is stored with a +128 offset
PLANE_HEADER_SIZE = 1024    # 256 little-endian u32 Huffman frequencies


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


def _swap_32bit_words(buf):
    """Reverse the bytes inside every 32 bit word.

    Fraps writes the Huffman bitstream as little-endian words while the
    canonical codes are read MSB first, so each word must be byte-swapped
    before any bits are consumed.
    """
    out = bytearray(buf)
    for i in range(0, len(out) - 3, 4):
        out[i], out[i + 1], out[i + 2], out[i + 3] = (
            out[i + 3], out[i + 2], out[i + 1], out[i])
    return bytes(out)


def _decode_huff_plane(src, w, h, bias=0):
    """Decode one Huffman compressed plane.

    The first row stores absolute values (with ``bias`` added for chroma
    planes), every later row stores deltas against the row above.
    """
    if w <= 0 or h <= 0:
        raise FrapsError("invalid plane dimensions")
    if len(src) < PLANE_HEADER_SIZE:
        raise FrapsError("Fraps plane too short")
    counts = struct.unpack_from("<256I", src, 0)
    if not any(counts):
        raise FrapsError("Fraps plane has an empty Huffman table")
    trie = _build_huff_tree(counts)
    body = _swap_32bit_words(src[PLANE_HEADER_SIZE:])
    total_bits = len(body) * 8
    bitpos = 0
    out = bytearray(w * h)
    for row in range(h):
        base = row * w
        for col in range(w):
            node = trie
            while isinstance(node, dict):
                if bitpos >= total_bits:
                    raise FrapsError("truncated Huffman bitstream")
                bit = (body[bitpos >> 3] >> (7 - (bitpos & 7))) & 1
                bitpos += 1
                try:
                    node = node[bit]
                except (KeyError, IndexError, TypeError):
                    raise FrapsError("invalid Huffman code")
            if row == 0:
                out[col] = (node + bias) & 0xFF
            else:
                out[base + col] = (node + out[base - w + col]) & 0xFF
    return out


def _reorder_yuv420(src, w, h):
    """Convert a v0 macroblock-packed YUV420 buffer into planar layout."""
    if w & 1 or h & 1:
        raise FrapsError("Fraps v0 requires even dimensions")
    expected = w * h * 3 // 2
    if len(src) != expected:
        raise FrapsError("invalid Fraps v0 size")
    cw, ch = w // 2, h // 2
    y = bytearray(src[:w * h])
    chroma = src[w * h:]
    u = bytearray(cw * ch)
    v = bytearray(cw * ch)
    for j in range(ch):
        row = j * w
        out_row = j * cw
        for k in range(cw):
            u[out_row + k] = chroma[row + 2 * k]
            v[out_row + k] = chroma[row + 2 * k + 1]
    return y, u, v


def _non_emitted(version):
    return {"ok": True, "emitted": False, "version": version,
            "fmt": None, "crc32": None}


def _plane_slices(body):
    if len(body) < 16 or body[:4] != FPS_TAG:
        raise FrapsError("invalid Fraps v2+ header")
    offs = [struct.unpack_from("<I", body, 4 + i * 4)[0] for i in range(3)]
    bounds = offs + [len(body)]
    if not (16 <= bounds[0] <= bounds[1] <= bounds[2] <= bounds[3]):
        raise FrapsError("invalid Fraps plane offsets")
    return [body[bounds[i]:bounds[i + 1]] for i in range(3)]


def _decode_bgr24(planes, w, h):
    """v3/v5: planes are stored bottom up as B-delta, G, R-delta."""
    p0 = _decode_huff_plane(planes[0], w, h)
    p1 = _decode_huff_plane(planes[1], w, h)
    p2 = _decode_huff_plane(planes[2], w, h)
    out = bytearray(w * h * 3)
    for row in range(h):
        src_row = h - 1 - row  # vertical flip while assembling
        for col in range(w):
            si = src_row * w + col
            di = (row * w + col) * 3
            green = p1[si]
            out[di] = (p0[si] + green) & 0xFF      # B = (B - G) + G
            out[di + 1] = green                    # G
            out[di + 2] = (p2[si] + green) & 0xFF  # R = (R - G) + G
    return out


def decode_frame(pkt, width, height):
    if len(pkt) < 4:
        raise FrapsError("Fraps packet too short")
    if not width or not height:
        raise FrapsError("invalid dimensions")
    header = struct.unpack_from("<I", pkt, 0)[0]
    version = header & 0xFF
    if version > 5:
        raise FrapsError("unsupported Fraps version")

    # bit 31: repeat the previous frame, nothing new is emitted.
    if header & FLAG_REPEAT:
        return _non_emitted(version)

    # An 8 byte packet with an all-zero payload is a frame skip.  (A v1
    # PAL8 packet can also be 8 bytes for a 2x2 frame but carries real
    # index bytes, so the payload content disambiguates the two.)
    if len(pkt) == SKIP_FRAME_SIZE and not any(pkt[4:]):
        return _non_emitted(version)

    # bit 30: four extra header bytes are present.
    body_off = 8 if header & FLAG_EXTENDED else 4
    if len(pkt) < body_off:
        raise FrapsError("Fraps packet truncated")
    body = pkt[body_off:]

    if version == 0:
        y, u, v = _reorder_yuv420(body, width, height)
        crc = zlib.crc32(bytes(y) + bytes(u) + bytes(v))
        return {"ok": True, "emitted": True, "version": 0, "fmt": "yuv420",
                "crc32": "%08x" % crc}

    if version == 1:
        if len(body) != width * height:
            raise FrapsError("invalid Fraps v1 PAL8 size")
        return {"ok": True, "emitted": True, "version": 1, "fmt": "pal8",
                "crc32": "%08x" % zlib.crc32(body)}

    planes = _plane_slices(body)

    if version in (2, 4):
        if width & 1 or height & 1:
            raise FrapsError("Fraps YUV420 requires even dimensions")
        cw, ch = width // 2, height // 2
        y = _decode_huff_plane(planes[0], width, height)
        u = _decode_huff_plane(planes[1], cw, ch, CHROMA_BIAS)
        v = _decode_huff_plane(planes[2], cw, ch, CHROMA_BIAS)
        crc = zlib.crc32(bytes(y) + bytes(u) + bytes(v))
        return {"ok": True, "emitted": True, "version": version,
                "fmt": "yuv420", "crc32": "%08x" % crc}

    # version 3 / 5: Huffman coded pseudo-YUV BGR24
    out = _decode_bgr24(planes, width, height)
    return {"ok": True, "emitted": True, "version": version,
            "fmt": "bgr24", "crc32": "%08x" % zlib.crc32(out)}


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
            frames.append({"ok": False, "emitted": False, "version": None,
                           "fmt": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
