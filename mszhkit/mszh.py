"""LCL MSZH video frames (Avimszh) from a rip pack: MSZH decompression and the LCL image layouts."""
import struct
import zlib

TYPES = {0: "yuv111", 1: "yuv422", 2: "rgb24", 3: "yuv411", 4: "yuv211", 5: "yuv420"}


class MszhError(ValueError):
    pass


def decomp(src, size):
    """MSZH: a mask byte, high bit first; 0 copies four literal bytes, 1 reads a little-endian
    word with the length in the top five bits and the distance in the low eleven. A set bit
    copies 4*(length+1) bytes (length 0..31, so 4..128); an all-zero mask is simply eight
    literal operations (32 bytes), which is handled as a straight 32-byte copy."""
    out = bytearray()
    if not src:
        return out
    i = 1
    mask, bit = src[0], 0x80
    end = len(src)
    while i < end and len(out) < size:
        if not mask & bit:
            out += src[i:i + 4].ljust(4, b"\0")
            i += 4
        else:
            v = src[i] | (src[i + 1] << 8 if i + 1 < end else 0)
            i += 2
            cnt = ((v >> 11) + 1) * 4
            ofs = min(v & 0x7FF, len(out))
            cnt = min(cnt, size - len(out))
            if ofs:
                start = len(out) - ofs
                out += out[start:start + cnt]
            else:
                out += bytes(cnt)
        bit >>= 1
        if not bit:
            mask = src[i] if i < end else 0
            i += 1
            while not mask:
                if size - len(out) < 32 or end - i < 32:
                    break
                out += src[i:i + 32]
                i += 32
                mask = src[i] if i < end else 0
                i += 1
            bit = 0x80
    return out


def layout(itype, w, h):
    if itype == 0:
        return w * h * 3
    if itype == 1:
        return (w & ~3) * h * 2
    if itype == 2:
        return ((w * 3 + 3) & ~3) * h
    if itype == 3:
        return (w & ~3) * h // 2 * 3
    if itype == 4:
        return w * h * 2
    return w * h // 2 * 3


def convert(itype, w, h, enc):
    """Convert the stored samples to planes.

    The codec stores DIB-style pictures bottom up, so every plane is emitted with
    its rows reversed (top to bottom). RGB24 pixels are stored B,G,R with each row
    padded to a multiple of four bytes; the YUV types are packed in LCL blocks
    (four luma samples followed by that block's U then V samples)."""
    if itype == 2:
        stride = (w * 3 + 3) & ~3
        out = bytearray()
        for r in range(h - 1, -1, -1):
            base = r * stride
            for c in range(w):
                b, g, rr = enc[base + 3 * c], enc[base + 3 * c + 1], enc[base + 3 * c + 2]
                out += bytes((rr, g, b))
        return bytes(out)
    cw = {0: w, 1: (w + 1) // 2, 3: (w + 3) // 4, 4: (w + 1) // 2, 5: (w + 1) // 2}[itype]
    ch = (h + 1) // 2 if itype == 5 else h
    Y = [bytearray(w) for _ in range(h)]
    U = [bytearray(cw) for _ in range(ch)]
    V = [bytearray(cw) for _ in range(ch)]
    p = iter(enc)
    nxt = lambda: next(p, 0)
    if itype == 5:
        for r in range(0, h - 1, 2):
            y0, y1, cr = r, r + 1, r // 2
            for col in range(0, w - 1, 2):
                Y[y0][col], Y[y0][col + 1] = nxt(), nxt()
                Y[y1][col], Y[y1][col + 1] = nxt(), nxt()
                U[cr][col >> 1] = nxt()
                V[cr][col >> 1] = nxt()
    else:
        for r in range(h):
            y = r
            if itype == 0:
                for col in range(w):
                    Y[y][col] = nxt()
                    U[y][col] = nxt()
                    V[y][col] = nxt()
            elif itype == 4:
                for col in range(0, w - 1, 2):
                    Y[y][col], Y[y][col + 1] = nxt(), nxt()
                    U[y][col >> 1] = nxt()
                    V[y][col >> 1] = nxt()
            else:
                col = 0
                while col < w - 3:
                    for k in range(4):
                        Y[y][col + k] = nxt()
                    if itype == 1:
                        U[y][col >> 1], U[y][(col >> 1) + 1] = nxt(), nxt()
                        V[y][col >> 1], V[y][(col >> 1) + 1] = nxt(), nxt()
                    else:
                        U[y][col >> 2] = nxt()
                        V[y][col >> 2] = nxt()
                    col += 4
    planes = (Y, U, V)
    if itype == 5:
        planes = (Y[::-1], U[::-1], V[::-1])
    else:
        planes = ([bytes(r) for r in Y][::-1],
                  [bytes(r) for r in U][::-1],
                  [bytes(r) for r in V][::-1])
    out = bytearray()
    for plane in planes:
        for row in plane:
            out += row
    return bytes(out)


def parse(data):
    if data[:8] != b"MSZHPACK":
        raise MszhError("not an MSZH pack")
    w, h = struct.unpack_from("<HH", data, 8)
    extra = data[12:20]
    count, = struct.unpack_from("<H", data, 20)
    if len(extra) < 8 or extra[7] != 1:
        raise MszhError("not an MSZH stream")
    itype, comp, flags = extra[4], extra[5], extra[6]
    if itype not in TYPES:
        raise MszhError("unsupported image type")
    if comp != 0:
        raise MszhError("unsupported compression")
    if not w or not h:
        raise MszhError("empty picture")
    if itype == 5 and (h & 1 or w & 1) or itype in (4,) and w & 1:
        raise MszhError("unsupported dimensions")
    size = layout(itype, w, h)
    pos = 22
    frames = []
    prev = None
    for _ in range(count):
        if pos + 4 > len(data):
            raise MszhError("frame table is truncated")
        n, = struct.unpack_from("<I", data, pos)
        buf = data[pos + 4:pos + 4 + n]
        pos += 4 + n
        if len(buf) < n:
            raise MszhError("frame is truncated")
        try:
            if n == 0:
                if prev is None:
                    raise MszhError("null frame with no previous picture")
                frames.append({"state": "repeat", "crc32": "%08x" % zlib.crc32(prev)})
                continue
            enc = decomp(buf, size)
            if len(enc) < size:
                raise MszhError("decoded size differs")
            enc = bytes(enc[:size])
            pic = convert(itype, w, h, enc)
            prev = pic
            frames.append({"state": "decoded", "crc32": "%08x" % zlib.crc32(pic)})
        except MszhError:
            frames.append({"state": "error", "crc32": None})
    return {"width": w, "height": h, "type": TYPES[itype], "frames": frames}
