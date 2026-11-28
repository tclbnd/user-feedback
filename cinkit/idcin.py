"""id Software CIN cut-scenes (.cin): demux video and audio chunks, decode the Huffman-coded frames.

The on-disk layout, exactly as the original Quake II player reads it:

* 5 little-endian u32 header values: width, height, audio sample rate,
  bytes per audio sample, audio channels (a rate of 0 means no audio).
* 64 KB of Huffman tables: 256 order-1 contexts, each 256 symbol
  frequencies (one byte each).  Context ``p`` is used after emitting
  pixel value ``p``; decoding starts in context 0 and the context is the
  previous pixel *across the whole picture* (there is no reset per row).
* Chunks.  Each starts with a u32 command: ``1`` means a new 768-byte
  palette follows, ``2`` is the end-of-file command, anything else is a
  plain frame.  After the optional palette comes a u32 frame size and the
  frame body: a u32 pixel count followed by the Huffman bitstream.
  Frames with audio are followed by that frame's audio bytes.

Huffman bits are read low bit first, matching ``Huff_getBit`` in the
original player.  The trees are rebuilt with the same smallest-count
merge rule; when counts tie the lowest node index wins.
"""
import zlib

TOKENS = 256
PALETTE_BYTES = 256 * 3
TABLES_BYTES = 256 * 256
CMD_PALETTE = 1
CMD_END = 2


class CinError(ValueError):
    pass


def build_tree(counts):
    """Build one order-1 Huffman tree from 256 symbol frequencies.

    Mirrors the original player: repeatedly merge the two unused nodes
    with the smallest counts, appending each merged node.  On equal
    counts the node with the lowest index is taken, which is what a
    strict "smallest" scan yields.  Nodes 0-255 are symbol leaves; new
    internal nodes are appended from index 256.  Returns (children, root)
    where ``children[node]`` is the ``(zero, one)`` pair of child indices.
    """
    count = list(counts) + [0] * TOKENS
    used = [False] * (TOKENS * 2)
    children = {}
    n = TOKENS

    def smallest():
        best = 99999999
        node = -1
        for i in range(n):
            if used[i] or not count[i]:
                continue
            if count[i] < best:
                best, node = count[i], i
        if node >= 0:
            used[node] = True
        return node

    root = -1
    while True:
        a = smallest()
        if a < 0:
            break
        b = smallest()
        if b < 0:
            # A single live symbol: it is the root and codes as zero bits.
            root = a
            break
        children[n] = (a, b)
        count[n] = count[a] + count[b]
        root = n
        n += 1
    return children, root


class _BitReader:
    """Read individual bits low bit first, as Huff_getBit does."""

    def __init__(self, data):
        self.data = data
        self.pos = 0
        self.acc = 0
        self.bits = 0

    def get_bit(self):
        if not self.bits:
            if self.pos >= len(self.data):
                raise CinError("Huffman data ends early")
            self.acc = self.data[self.pos]
            self.pos += 1
            self.bits = 8
        bit = self.acc & 1
        self.acc >>= 1
        self.bits -= 1
        return bit


def decode_frame(trees, w, h, body):
    """Decode one frame body (pixel-count prefix already removed)."""
    bits = _BitReader(body)
    out = bytearray(w * h)
    prev = 0
    for i in range(w * h):
        children, root = trees[prev]
        node = root
        while node >= TOKENS:
            node = children[node][bits.get_bit()]
        out[i] = node
        # The next pixel's context is this pixel; rows do not reset it.
        prev = node
    return out


def expand_palette(raw):
    """Turn 768 stored palette bytes into 256 RGB triples.

    The original player targets a 6-bit VGA palette: every channel holds a
    value in 0..63, widened to 8 bits by repeating the top two bits in the
    low positions (``(c << 2) | (c >> 4)``), so 63 becomes 255.

    Some files instead store a full 8-bit palette (channels using values
    above 63).  Those already carry eight bits per channel and must be
    used verbatim; applying the 6-bit widening would shift and wrap them
    into the wrong, washed-out colours.  The palette depth is therefore
    detected from the data itself: a palette whose channels all fit in
    six bits is widened, anything else is treated as 8-bit.
    """
    six_bit = max(raw) <= 63
    pal = []
    for i in range(TOKENS):
        if six_bit:
            pal.append(tuple((c << 2) | (c >> 4) for c in raw[3 * i:3 * i + 3]))
        else:
            pal.append(tuple(raw[3 * i:3 * i + 3]))
    return pal


def parse(data):
    if len(data) < 20 + TABLES_BYTES:
        raise CinError("file is too short for the header and Huffman tables")
    w, h, rate, bps, ch = (int.from_bytes(data[k:k + 4], "little") for k in range(0, 20, 4))
    if not w or not h or w * h > 1 << 20:
        raise CinError("bad picture size")
    audio = rate > 0
    if audio and (rate < 14 or bps not in (1, 2) or ch not in (1, 2)):
        raise CinError("bad audio parameters")

    tables = data[20:20 + TABLES_BYTES]
    trees = [build_tree(tables[p * 256:(p + 1) * 256]) for p in range(TOKENS)]

    # Audio per video frame alternates floor/ceil(rate / 14) sample groups,
    # starting with the short one, exactly as the original player schedules it.
    frame_bytes = (rate // 14) * bps * ch if audio else 0
    frame_bytes_alt = ((rate + 13) // 14) * bps * ch if audio else 0

    pos = 20 + TABLES_BYTES
    palette = [(0, 0, 0)] * TOKENS
    frames = []
    pcm = bytearray()
    flip = 0
    ended = "eof"

    while pos < len(data):
        if pos + 4 > len(data):
            break
        cmd = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        if cmd == CMD_END:
            ended = "end"
            break
        changed = cmd == CMD_PALETTE
        if changed:
            raw = data[pos:pos + PALETTE_BYTES]
            if len(raw) != PALETTE_BYTES:
                raise CinError("palette is truncated")
            pos += PALETTE_BYTES
            palette = expand_palette(raw)

        if pos + 4 > len(data):
            raise CinError("frame size is truncated")
        size = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        body = data[pos:pos + size]
        if len(body) != size:
            raise CinError("frame data is truncated")
        pos += size

        # The body begins with the pixel count; the Huffman bitstream follows.
        if size < 4:
            raise CinError("frame body is too short for its pixel count")
        pixel_count = int.from_bytes(body[:4], "little")
        if pixel_count != w * h:
            raise CinError("frame pixel count does not match the picture size")
        try:
            idx = decode_frame(trees, w, h, body[4:])
            rgb = b"".join(bytes(palette[i]) for i in idx)
            frames.append({"palette": changed,
                           "crc32": "%08x" % zlib.crc32(rgb),
                           "colours": len(set(idx))})
        except CinError:
            frames.append({"palette": changed, "crc32": None, "colours": None})

        if audio:
            n = frame_bytes_alt if flip else frame_bytes
            chunk = data[pos:pos + n]
            pcm += chunk
            pos += len(chunk)
            flip ^= 1

    out = {"width": w, "height": h, "frames": frames, "ended_by": ended, "audio": None}
    if audio:
        frame_count = len(pcm) // (bps * ch)
        if bps == 1:
            # Unsigned 8-bit PCM centred on 128, widened to 16 bits the way
            # the original player shifts it (one byte << 8), i.e. scale by 256.
            samples = [(b - 128) << 8 for b in pcm[:frame_count * ch]]
        else:
            samples = [int.from_bytes(pcm[k:k + 2], "little", signed=True)
                       for k in range(0, frame_count * ch * 2, 2)]
        out["audio"] = {
            "rate": rate,
            "channels": ch,
            "bits": bps * 8,
            "samples": frame_count,
            "peak": max((abs(s) for s in samples), default=0),
            "crc32": "%08x" % zlib.crc32(
                b"".join(s.to_bytes(2, "little", signed=True) for s in samples)),
        }
    return out

