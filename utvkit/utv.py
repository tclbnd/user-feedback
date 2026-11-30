"""UtVideo lossless video decoder (ULRG, ULY0, ULY2, ULY4)."""
import struct
import zlib

MAGIC = b"UTVF"
VALID_FOURCCS = {b"ULRG", b"ULY0", b"ULY2", b"ULY4"}
PRED_NONE = 0
PRED_LEFT = 1
PRED_GRADIENT = 2
PRED_MEDIAN = 3


class UtvError(ValueError):
    pass


def _mid_pred(a: int, b: int, c: int) -> int:
    if a > b:
        a, b = b, a
    if b > c:
        b = c
    if a > b:
        b = a
    return b


def _build_huff(lengths: bytes):
    active = []
    for sym, clen in enumerate(lengths):
        if clen == 255 or clen == 0:
            continue
        active.append((clen, sym))
    if not active:
        raise UtvError("empty Huffman table")
    # Sort by length then symbol ascending
    active.sort(key=lambda item: (item[0], item[1]))
    root = {}
    code = 0
    prev_len = active[0][0]
    for clen, sym in active:
        code <<= clen - prev_len
        node = root
        for shift in range(clen - 1, -1, -1):
            b = (code >> shift) & 1
            node = node.setdefault(b, {})
        node["sym"] = sym
        code += 1
        prev_len = clen
    return root


def _decode_plane(src: bytes, width: int, height: int, slices: int, use_left_pred: bool) -> bytearray:
    trie = _build_huff(src[:256])
    dst = bytearray(width * height)
    slice_ends = struct.unpack_from(f"<{slices}I", src, 256)
    data_base = 256 + 4 * slices
    send = 0
    prev_end = 0
    for s in range(slices):
        sstart = send
        send = (height * (s + 1)) // slices
        cur_end = slice_ends[s]
        raw_slice = src[data_base + prev_end : data_base + cur_end]
        prev_end = cur_end
        bpos = 0
        bitlen = len(raw_slice) * 8
        prev = 0
        for y in range(sstart, send):
            row_off = y * width
            for x in range(width):
                node = trie
                while "sym" not in node:
                    if bpos >= bitlen:
                        raise UtvError("truncated bitstream")
                    bit = (raw_slice[bpos >> 3] >> (7 - (bpos & 7))) & 1
                    bpos += 1
                    node = node[bit]
                pix = node["sym"]
                if use_left_pred:
                    prev = (prev + pix) & 0xFF
                    pix = prev
                dst[row_off + x] = pix
    return dst


def _restore_median(plane: bytearray, width: int, height: int, slices: int):
    send = 0
    for s in range(slices):
        sstart = send
        send = (height * (s + 1)) // slices
        if send <= sstart:
            continue
        off0 = sstart * width
        for x in range(1, width):
            plane[off0 + x] = (plane[off0 + x] + plane[off0 + x - 1]) & 0xFF
        for y in range(sstart + 1, send):
            off = y * width
            top_off = (y - 1) * width
            plane[off] = (plane[off] + plane[top_off]) & 0xFF
            for x in range(1, width):
                a = plane[off + x - 1]
                b = plane[top_off + x]
                c = plane[top_off + x - 1]
                plane[off + x] = (plane[off + x] + _mid_pred(a, b, (a + b - c) & 0xFF)) & 0xFF


def _decode_frame(payload: bytes, fourcc: bytes, width: int, height: int, slices: int, interlaced: bool) -> bytes:
    pos = 0
    plane_slices = []
    for _ in range(3):
        start = pos
        ends = struct.unpack_from(f"<{slices}I", payload, pos + 256)
        plane_end = pos + 256 + 4 * slices + ends[-1]
        plane_slices.append(payload[start:plane_end])
        pos = plane_end
    frame_info = struct.unpack_from("<I", payload, pos)[0]
    pred = (frame_info >> 8) & 3

    planes = []
    for pno in range(3):
        pl = _decode_plane(plane_slices[pno], width, height, slices, pred == PRED_LEFT)
        if pred == PRED_MEDIAN:
            _restore_median(pl, width, height, slices)
        planes.append(pl)

    if fourcc == b"ULRG":
        rgb = bytearray(width * height * 3)
        for i in range(width * height):
            rgb[i * 3] = planes[0][i]
            rgb[i * 3 + 1] = planes[1][i]
            rgb[i * 3 + 2] = planes[2][i]
        return bytes(rgb)
    return bytes(planes[0]) + bytes(planes[1]) + bytes(planes[2])


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 20:
        raise UtvError("truncated UTVF header")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise UtvError("bad UTVF magic")
    fourcc = data[4:8]
    if fourcc not in VALID_FOURCCS:
        raise UtvError(f"unsupported UtVideo FourCC {fourcc!r}")
    width, height, flags, frame_count = struct.unpack_from("<HHII", data, 8)
    slices = ((flags >> 24) & 0xFF) + 1
    interlaced = bool(flags & 0x800)

    pos = 20
    frames = []
    for idx in range(frame_count):
        fsize = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        fbuf = data[pos : pos + fsize]
        pos += fsize
        raw = _decode_frame(fbuf, fourcc, width, height, slices, interlaced)
        frames.append({
            "index": idx,
            "ok": True,
            "crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
        })

    return {
        "fourcc": fourcc.decode("ascii"),
        "width": width,
        "height": height,
        "slices": slices,
        "interlaced": interlaced,
        "frames": frames,
    }
