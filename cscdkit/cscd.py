"""CamStudio video (.cscd): screen capture decoder.

Every packet starts with a flags byte followed by one reserved byte and the
compressed pixel data::

    bit 0      1 = key frame, 0 = delta frame
    bits 1-3   compression: 0 = LZO1X, 1 = zlib

The pixel data describes a DIB style, bottom-up image whose rows are padded
to a multiple of four bytes.  Key frames replace the previous picture, delta
frames are added to it byte by byte modulo 256.  The decoded picture handed
to the caller is tightly packed (``width * height * bpp / 8`` bytes) and
top-down.
"""
import struct
import zlib

MAGIC = b"CSCDSEQ0"

MODE_LZO = 0
MODE_ZLIB = 1

MODE_NAMES = {MODE_LZO: "lzo", MODE_ZLIB: "zlib"}

#: Largest distance the LZO1X "short match" form can address.
_LZO_M2_MAX_OFFSET = 0x0800


class CscdError(ValueError):
    pass


def _bad_frame():
    return {"ok": False, "keyframe": False, "mode": None, "crc32": None}


# ---------------------------------------------------------------------------
# LZO1X
# ---------------------------------------------------------------------------

def lzo1x_decompress(src, limit=None):
    """Decompress a raw LZO1X block (``lzo1x_1_compress`` output).

    ``limit`` is an optional upper bound for the decompressed size; it keeps
    damaged packets from allocating unbounded memory.
    """
    src = bytes(src)
    size = len(src)
    if not size:
        raise CscdError("empty LZO block")

    out = bytearray()
    ip = 0

    def read_byte():
        nonlocal ip
        if ip >= size:
            raise CscdError("truncated LZO block")
        value = src[ip]
        ip += 1
        return value

    def emit(data):
        out.extend(data)
        if limit is not None and len(out) > limit:
            raise CscdError("LZO output exceeds expected size")

    def emit_literals(count):
        nonlocal ip
        if ip + count > size:
            raise CscdError("truncated LZO block")
        emit(src[ip:ip + count])
        ip += count

    def copy_match(distance, length):
        start = len(out) - distance
        if start < 0:
            raise CscdError("invalid LZO back-reference")
        if limit is not None and len(out) + length > limit:
            raise CscdError("LZO output exceeds expected size")
        if distance >= length:
            out.extend(out[start:start + length])
        else:
            # Overlapping copy: LZO relies on this for run-length encoding.
            for i in range(length):
                out.append(out[start + i])

    def long_length(base):
        """Read a 255-extended length and add ``base`` to it."""
        nonlocal ip
        total = 0
        while True:
            value = read_byte()
            if value:
                break
            total += 255
        return total + base + value

    t = read_byte()
    if t > 17:
        # Stream starts with a plain literal run instead of a run token.
        count = t - 17
        if count < 4:
            # Fewer than four literals are followed by a match instruction.
            emit_literals(count)
            t = read_byte()
            state = "match"
        else:
            emit_literals(count)
            state = "first_literal_run"
    else:
        ip -= 1
        state = "run"

    while True:
        if state == "run":
            t = read_byte()
            if t >= 16:
                state = "match"
                continue
            if t == 0:
                t = long_length(15)
            emit_literals(t + 3)
            state = "first_literal_run"
            continue

        if state == "first_literal_run":
            t = read_byte()
            if t >= 16:
                state = "match"
                continue
            distance = (1 + _LZO_M2_MAX_OFFSET) + (t >> 2) + (read_byte() << 2)
            copy_match(distance, 3)
            state = "match_done"
            continue

        if state == "match":
            if t >= 64:
                distance = 1 + ((t >> 2) & 7) + (read_byte() << 3)
                length = (t >> 5) - 1 + 2
            elif t >= 32:
                length = t & 31
                if length == 0:
                    length = long_length(31)
                distance = 1 + (read_byte() >> 2) + (read_byte() << 6)
                length += 2
            elif t >= 16:
                distance = ((t & 8) << 11) + (read_byte() >> 2)
                distance += read_byte() << 6
                if distance == 0:
                    return bytes(out)  # end-of-stream marker
                distance += 0x4000
                length = t & 7
                if length == 0:
                    length = long_length(7)
                length += 2
            else:
                distance = 1 + (t >> 2) + (read_byte() << 2)
                copy_match(distance, 2)
                state = "match_done"
                continue
            copy_match(distance, length)
            state = "match_done"
            continue

        if state == "match_done":
            # Low two bits of the distance byte hold a trailing literal count.
            t = src[ip - 2] & 3
            state = "match_next" if t else "run"
            continue

        if state == "match_next":
            emit_literals(t)
            t = read_byte()
            state = "match"
            continue

        raise AssertionError("unreachable LZO state: %s" % state)


# ---------------------------------------------------------------------------
# Compression back-ends
# ---------------------------------------------------------------------------

def _zlib_decompress(payload, limit):
    dobj = zlib.decompressobj()
    try:
        raw = dobj.decompress(payload, limit + 1)
    except zlib.error as exc:
        raise CscdError("zlib decompression failed") from exc
    if len(raw) > limit or dobj.unconsumed_tail:
        raise CscdError("decoded size mismatch")
    if not dobj.eof:
        raise CscdError("zlib decompression failed")
    return raw


def _lzo_decompress(payload, limit):
    try:
        return lzo1x_decompress(payload, limit)
    except CscdError:
        raise
    except (IndexError, ValueError) as exc:  # pragma: no cover - defensive
        raise CscdError("LZO decompression failed") from exc


# ---------------------------------------------------------------------------
# Row layout
# ---------------------------------------------------------------------------

def _row_layout(width, height, bpp):
    """Return ``(bytes_per_pixel, tight_line, aligned_line)`` for a picture."""
    comp = bpp // 8
    tight = width * comp
    aligned = (tight + 3) & ~3
    return comp, tight, aligned


def _frame_size_limit(width, height, bpp):
    """Upper bound accepted for a decompressed frame."""
    _comp, tight, aligned = _row_layout(width, height, bpp)
    return max(aligned, tight) * height


def _decode_stride(length, tight, aligned, height):
    """Work out the row stride a decompressed frame was encoded with.

    Normal frames use the 4-byte aligned stride.  Older encoders derived the
    row padding from a different width alignment, which yields shorter frames
    with a stride anywhere between the tight and the aligned row length.  Those
    are accepted as long as every row still has room for the pixels and the
    whole frame is no larger than an aligned one.
    """
    if height and tight * height <= length <= aligned * height:
        if length % height == 0:
            stride = length // height
            if tight <= stride <= aligned:
                return stride
        if length == aligned * (height - 1) + tight:
            # Historical encoder: padding omitted from the last stored row.
            return aligned
    raise CscdError("decoded size mismatch")


def _unpack_rows(raw, stride, tight, height):
    """Drop row padding and flip the bottom-up image to a top-down buffer."""
    out = bytearray(tight * height)
    for row in range(height):
        start = (height - 1 - row) * stride
        end = start + tight
        if end > len(raw):
            raise CscdError("decoded size mismatch")
        out[row * tight:row * tight + tight] = raw[start:end]
    return out


# ---------------------------------------------------------------------------
# Frames and stream
# ---------------------------------------------------------------------------

def decode_frame(pkt, width, height, bpp, pic):
    """Decode one packet into ``pic`` (a tight, top-down bytearray)."""
    if len(pkt) < 2:
        raise CscdError("coded frame too small")
    _comp, tight, aligned = _row_layout(width, height, bpp)
    limit = _frame_size_limit(width, height, bpp)
    flags = pkt[0]
    mode = (flags >> 1) & 7
    payload = pkt[2:]
    if mode == MODE_ZLIB:
        raw = _zlib_decompress(payload, limit)
    elif mode == MODE_LZO:
        raw = _lzo_decompress(payload, limit)
    else:
        raise CscdError("unsupported compression mode %d" % mode)

    stride = _decode_stride(len(raw), tight, aligned, height)
    frame = _unpack_rows(raw, stride, tight, height)
    if len(frame) != len(pic):
        raise CscdError("decoded size mismatch")

    is_key = bool(flags & 1)
    if is_key:
        pic[:] = frame
    else:
        merged = bytearray(len(frame))
        for i in range(len(frame)):
            merged[i] = (pic[i] + frame[i]) & 0xFF
        pic[:] = merged
    return {"ok": True, "keyframe": is_key, "mode": MODE_NAMES[mode],
            "crc32": "%08x" % zlib.crc32(pic)}


def parse(data):
    data = bytes(data)
    if len(data) < 15 or data[:8] != MAGIC:
        raise CscdError("not a CSCD stream")
    width, height, bpp, count = struct.unpack_from("<HHBH", data, 8)
    if not width or not height or bpp not in (16, 24, 32):
        raise CscdError("invalid CSCD header")
    _comp, tight, _aligned = _row_layout(width, height, bpp)
    pic = bytearray(tight * height)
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
        except Exception:
            # A single damaged packet must not abort the whole stream; the
            # last good picture is kept for the following delta frames.
            frames.append(_bad_frame())
    return {"width": width, "height": height, "bpp": bpp, "frames": frames}
