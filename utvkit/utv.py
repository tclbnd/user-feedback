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
    """Build a canonical UtVideo Huffman lookup table.

    The wire table stores one code length per symbol.  Length 255 marks an
    unused symbol (length 0 is also tolerated).  UtVideo emits a *complete*
    canonical table: codes are assigned in ascending (length, symbol) order
    starting at zero.  The bitstream itself is packed LSB-first, so the stored
    canonical (MSB-written) value is bit-reversed before lookup.

    Returns ``(table, constant)`` where ``table`` maps ``(length, value)`` to
    a symbol and ``constant`` is the symbol of a single-symbol constant plane
    (``None`` for a normal multi-symbol table).
    """
    active = [(clen, sym) for sym, clen in enumerate(lengths) if clen not in (0, 255)]
    if not active:
        raise UtvError("empty Huffman table")
    active.sort()

    # A table with exactly one code length (UtVideo always encodes that with a
    # single length-1 symbol) describes a constant plane: the slice carries no
    # entropy bits at all and every sample equals that symbol.
    if len(active) == 1:
        if active[0][0] != 1:
            raise UtvError("invalid single-symbol Huffman table")
        return {}, active[0][1]

    table = {}
    code = 0
    prev_len = active[0][0]
    for clen, sym in active:
        code <<= clen - prev_len
        reversed_code = 0
        for bit_index in range(clen):
            reversed_code = (reversed_code << 1) | ((code >> bit_index) & 1)
        table[(clen, reversed_code)] = sym
        code += 1
        prev_len = clen
    return table, None


def _plane_dims(fourcc: bytes, width: int, height: int, plane: int, interlaced: bool):
    """Return the coded (width, height) of one component plane.

    Plane 0 is always full-resolution luma (or an RGB component); only the
    chroma planes (1 and 2) are sub-sampled for 4:2:2 / 4:2:0.
    """
    if plane == 0 or fourcc == b"ULRG" or fourcc == b"ULY4":
        pw, ph = width, height
    elif fourcc == b"ULY2":  # 4:2:2 -> horizontal chroma sub-sampling
        pw, ph = (width + 1) // 2, height
    else:  # ULY0 -> 4:2:0 -> horizontal + vertical chroma sub-sampling
        pw, ph = (width + 1) // 2, (height + 1) // 2
    if interlaced:
        # Each plane is coded as two independent half-height fields.
        ph //= 2
    return pw, ph


def _check_chroma_dims(fourcc: bytes, width: int, height: int):
    """Reject streams whose luma size cannot carry the chroma sub-sampling."""
    if fourcc == b"ULY0":
        if width < 2 or height < 2 or (width & 1) or (height & 1):
            raise UtvError("ULY0 (4:2:0) requires even width and height >= 2")
    elif fourcc == b"ULY2":
        if width < 2 or (width & 1):
            raise UtvError("ULY2 (4:2:2) requires even width >= 2")


def _decode_plane(src: bytes, pw: int, ph: int, slices: int, pred: int,
                  interlaced: bool):
    """Decode one component plane.

    Returns ``(plane, errors)`` where ``plane`` is a full ``pw*ph`` bytearray
    in *coded field* order for interlaced content and ``errors`` lists
    human-readable messages for any slices whose packet was damaged.
    """
    table, constant = _build_huff(src[:256])
    slice_ends = struct.unpack_from(f"<{slices}I", src, 256)
    data_base = 256 + 4 * slices
    # For interlaced content the buffer holds both fields back-to-back; the
    # caller weaves them into the full-height plane afterwards.
    total_rows = ph * slices if interlaced else ph
    plane = bytearray(pw * total_rows)
    errors = []

    if constant is not None:
        # Constant plane: no entropy data is present regardless of slice sizes.
        plane[:] = bytes([constant]) * (pw * total_rows)
        return plane, errors

    prev_end = 0
    for s in range(slices):
        cur_end = slice_ends[s]
        if cur_end < prev_end or data_base + cur_end > len(src):
            raise UtvError(f"slice {s} offset out of bounds")
        raw = src[data_base + prev_end:data_base + cur_end]
        prev_end = cur_end

        if interlaced:
            # In interlaced content every slice carries one complete field;
            # the two slices are stored back-to-back as the top then bottom
            # field of the coded (half-height) plane.
            sstart = s * ph
            send = sstart + ph
        else:
            sstart = (ph * s) // slices
            send = (ph * (s + 1)) // slices
        expected = (send - sstart) * pw
        nbits = len(raw) * 8
        bpos = 0
        value = 0
        length = 0
        produced = 0
        truncated = False

        prev_left = 0  # running left predictor, continuous across rows
        for y in range(sstart, send):
            row_off = y * pw
            for x in range(pw):
                symbol = None
                while symbol is None:
                    if bpos >= nbits:
                        truncated = True
                        symbol = 0  # damaged packet: fill the remainder safely
                        break
                    bit = (raw[bpos >> 3] >> (bpos & 7)) & 1  # LSB-first
                    bpos += 1
                    value |= bit << length
                    length += 1
                    hit = table.get((length, value))
                    if hit is not None:
                        symbol = hit
                        value = 0
                        length = 0
                produced += 1

                if pred == PRED_LEFT:
                    # PRED_LEFT is one running sum for the whole slice; only
                    # the slice's first sample starts from a zero predictor.
                    prev_left = (prev_left + symbol) & 0xFF
                    symbol = prev_left
                plane[row_off + x] = symbol

        if truncated or produced != expected:
            errors.append(
                f"slice {s}: truncated bitstream ({produced}/{expected} samples)"
            )

    if pred in (PRED_GRADIENT, PRED_MEDIAN):
        _restore_spatial(plane, pw, ph, slices, pred, interlaced)
    return plane, errors


def _restore_spatial(plane: bytearray, pw: int, ph: int, slices: int,
                     pred: int, interlaced: bool):
    """Reverse in-plane spatial prediction independently per slice/field."""
    if interlaced:
        # Each slice is a complete field occupying ``ph`` coded rows.
        ranges = [(s * ph, (s + 1) * ph) for s in range(slices)]
    else:
        ranges = []
        send = 0
        for s in range(slices):
            sstart = send
            send = (ph * (s + 1)) // slices
            ranges.append((sstart, send))

    for sstart, send in ranges:
        if send <= sstart:
            continue
        off0 = sstart * pw

        if pred == PRED_GRADIENT:
            # First row: left prediction.
            for x in range(1, pw):
                plane[off0 + x] = (plane[off0 + x] + plane[off0 + x - 1]) & 0xFF
            for y in range(sstart + 1, send):
                off = y * pw
                top = (y - 1) * pw
                plane[off] = (plane[off] + plane[top]) & 0xFF
                for x in range(1, pw):
                    grad = (plane[top + x] + plane[off + x - 1]
                            - plane[top + x - 1]) & 0xFF
                    plane[off + x] = (plane[off + x] + grad) & 0xFF
        else:  # PRED_MEDIAN
            for x in range(1, pw):
                plane[off0 + x] = (plane[off0 + x] + plane[off0 + x - 1]) & 0xFF
            for y in range(sstart + 1, send):
                off = y * pw
                top = (y - 1) * pw
                plane[off] = (plane[off] + plane[top]) & 0xFF
                for x in range(1, pw):
                    a = plane[off + x - 1]
                    b = plane[top + x]
                    c = plane[top + x - 1]
                    # The median-of-three predictor consumes the *unmasked*
                    # gradient (it may exceed one byte); only the final
                    # residual addition wraps modulo 256.
                    plane[off + x] = (
                        plane[off + x] + _mid_pred(a, b, a + b - c)
                    ) & 0xFF


def _weave_fields(field: bytearray, pw: int, ph_full: int) -> bytearray:
    """Interleave two half-height fields back into a full-height plane.

    The coded buffer holds the top field (even output rows) followed by the
    bottom field (odd output rows).
    """
    half = ph_full // 2
    out = bytearray(pw * ph_full)
    for y in range(2 * half):
        field_index = y & 1
        src_row = field_index * half + y // 2
        out[y * pw:(y + 1) * pw] = field[src_row * pw:(src_row + 1) * pw]
    return out


def _undo_rgb_decorrelation(planes, count: int, frame_info: int):
    """Reverse UtVideo's G-referenced RGB decorrelation in place."""
    g = planes[1]
    if frame_info & 1:
        r = planes[0]
        b = planes[2]
        for i in range(count):
            r[i] = (r[i] + g[i]) & 0xFF
            b[i] = (b[i] + g[i]) & 0xFF


def _decode_frame(payload: bytes, fourcc: bytes, width: int, height: int,
                  slices: int, interlaced: bool):
    """Decode one frame packet.

    Returns ``(raw, errors)``.  ``raw`` is interleaved RGB24 for ULRG or
    concatenated Y/U/V planes otherwise.  Per-slice damage is collected in
    ``errors`` instead of aborting the whole frame.
    """
    if len(payload) < 4:
        raise UtvError("frame packet too short")
    frame_info = struct.unpack_from("<I", payload, len(payload) - 4)[0]
    pred = (frame_info >> 8) & 3

    plane_blobs = []
    pos = 0
    for pno in range(3):
        if pos + 256 + 4 * slices > len(payload) - 4:
            raise UtvError(f"plane {pno} header truncated")
        ends = struct.unpack_from(f"<{slices}I", payload, pos + 256)
        plane_len = 256 + 4 * slices + ends[-1]
        if pos + plane_len > len(payload) - 4:
            raise UtvError(f"plane {pno} data truncated")
        plane_blobs.append(payload[pos:pos + plane_len])
        pos += plane_len

    errors = []
    decoded = []
    for pno, blob in enumerate(plane_blobs):
        pw, field_h = _plane_dims(fourcc, width, height, pno, interlaced)
        plane, perr = _decode_plane(blob, pw, field_h, slices, pred, interlaced)
        for msg in perr:
            errors.append(f"plane {pno} {msg}")
        if interlaced:
            # ``plane`` holds top then bottom field; weave into full height.
            plane = _weave_fields(plane, pw, field_h * 2)
        decoded.append(plane)

    count = width * height
    if fourcc == b"ULRG":
        _undo_rgb_decorrelation(decoded, count, frame_info)
        r, g, b = decoded
        rgb = bytearray(count * 3)
        rgb[0::3] = r
        rgb[1::3] = g
        rgb[2::3] = b
        return bytes(rgb), errors
    return b"".join(bytes(p) for p in decoded), errors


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
    _check_chroma_dims(fourcc, width, height)

    pos = 20
    frames = []
    for idx in range(frame_count):
        if pos + 4 > len(data):
            raise UtvError("truncated frame index")
        fsize = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + fsize > len(data):
            raise UtvError(f"frame {idx} packet truncated")
        fbuf = data[pos:pos + fsize]
        pos += fsize
        try:
            raw, errors = _decode_frame(fbuf, fourcc, width, height, slices,
                                        interlaced)
        except UtvError as exc:
            # A wholly undecodable packet is isolated to this single frame;
            # subsequent frames remain decodable.
            frames.append({
                "index": idx,
                "ok": False,
                "crc32": None,
                "error": str(exc),
            })
            continue
        entry = {
            "index": idx,
            "ok": not errors,
            "crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
        }
        if errors:
            entry["error"] = "; ".join(errors)
        frames.append(entry)

    return {
        "fourcc": fourcc.decode("ascii"),
        "width": width,
        "height": height,
        "slices": slices,
        "interlaced": interlaced,
        "frames": frames,
    }
