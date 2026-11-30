import pathlib
import struct
import unittest

from utvkit.utv import (
    MAGIC,
    PRED_GRADIENT,
    PRED_LEFT,
    PRED_MEDIAN,
    PRED_NONE,
    UtvError,
    parse,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


# --------------------------------------------------------------------------- #
# Independent, specification-driven UtVideo frame encoder used only by tests. #
# It builds canonical LSB-first Huffman streams so the decoder can be checked  #
# against a known-good round trip rather than against its own constants.      #
# --------------------------------------------------------------------------- #
def _canonical_codes(length_table):
    active = sorted((ln, sym) for sym, ln in enumerate(length_table)
                    if ln not in (0, 255))
    codes = {}
    code = 0
    prev = active[0][0]
    for ln, sym in active:
        code <<= ln - prev
        codes[sym] = (code, ln)
        code += 1
        prev = ln
    return codes


def _lengths_from_freq(freq):
    """Return valid length-limited (max 8) complete canonical Huffman lengths.

    Round-trip tests only require a prefix-free complete table rather than an
    optimal one, so a balanced canonical assignment within the 8-bit limit is
    sufficient and provably valid.
    """
    symbols = [i for i, f in enumerate(freq) if f]
    n = len(symbols)
    lengths = [255] * 256
    if n == 1:
        lengths[symbols[0]] = 1
        return bytes(lengths)

    full_levels = (n - 1).bit_length()  # depth of a balanced tree
    # Number of leaves that must sit one level shallower to hit Kraft == 1.
    cap = 1 << full_levels
    shallow = cap - n  # leaves placed at depth full_levels - 1
    for idx, sym in enumerate(symbols):
        lengths[sym] = full_levels - 1 if idx < shallow else full_levels
    return bytes(lengths)


class _BitWriter:
    def __init__(self):
        self.bytes = bytearray()
        self.acc = 0
        self.nbits = 0

    def write(self, value, length):
        # UtVideo packs canonical (MSB-form) codes into an LSB-first byte
        # stream: the most-significant code bit is emitted first and lands in
        # the lowest wire bit, exactly matching the decoder's accumulation.
        for i in range(length - 1, -1, -1):
            self.acc |= ((value >> i) & 1) << self.nbits
            self.nbits += 1
            if self.nbits == 8:
                self.bytes.append(self.acc)
                self.acc = 0
                self.nbits = 0

    def finish(self):
        if self.nbits:
            self.bytes.append(self.acc)
        return bytes(self.bytes)


def _predict_plane(plane, pw, ph, slices, pred):
    """Return residuals produced by the given prediction mode.

    Prediction is independent per slice: the top-left pixel of every slice is
    coded raw and there is no reference across a slice boundary.
    """
    res = bytearray(pw * ph)
    send = 0
    for s in range(slices):
        sstart = send
        send = (ph * (s + 1)) // slices
        running = 0
        for y in range(sstart, send):
            off = y * pw
            for x in range(pw):
                v = plane[off + x]
                first_row = y == sstart
                if pred == PRED_NONE or (first_row and x == 0):
                    p = 0
                elif first_row:
                    p = plane[off + x - 1]
                elif pred == PRED_LEFT:
                    # One continuous running predictor across the whole slice.
                    p = running
                elif x == 0:
                    p = plane[(y - 1) * pw]
                elif pred == PRED_GRADIENT:
                    p = (plane[(y - 1) * pw + x] + plane[off + x - 1]
                         - plane[(y - 1) * pw + x - 1]) & 0xFF
                else:
                    a = plane[off + x - 1]
                    b = plane[(y - 1) * pw + x]
                    c = plane[(y - 1) * pw + x - 1]
                    lo, hi = (a, b) if a <= b else (b, a)
                    p = min(max(a + b - c, lo), hi)
                res[off + x] = (v - p) & 0xFF
                if pred == PRED_LEFT and not (first_row and x == 0):
                    running = v
    return res


def _encode_plane(plane, pw, ph, slices, pred=PRED_NONE):
    coded = _predict_plane(plane, pw, ph, slices, pred)
    freq = [0] * 256
    for v in coded:
        freq[v] += 1
    lengths = _lengths_from_freq(freq)
    active = [ln for ln in lengths if ln not in (0, 255)]
    if len(active) == 1:
        sym = next(s for s in range(256) if lengths[s] != 255)
        # Constant plane: single length-1 symbol, empty slice payloads.
        out = bytes(lengths) + struct.pack("<%dI" % slices, *([0] * slices))
        return out, sym
    codes = _canonical_codes(lengths)
    pieces = []
    ends = []
    total = 0
    send = 0
    for s in range(slices):
        sstart = send
        send = (ph * (s + 1)) // slices
        bw = _BitWriter()
        for y in range(sstart, send):
            for x in range(pw):
                code, ln = codes[coded[y * pw + x]]
                bw.write(code, ln)
        chunk = bw.finish()
        pieces.append(chunk)
        total += len(chunk)
        ends.append(total)
    return bytes(lengths) + struct.pack("<%dI" % slices, *ends) + b"".join(pieces), None


def _split_fields(plane, pw, ph):
    half = ph // 2
    top = bytearray(pw * half)
    bottom = bytearray(pw * half)
    for y in range(2 * half):
        dst = top if (y & 1) == 0 else bottom
        dst[(y // 2) * pw:(y // 2 + 1) * pw] = plane[y * pw:(y + 1) * pw]
    return top, bottom


def _shared_field_lengths(top_coded, bot_coded):
    """Build one canonical length table covering both fields' symbol sets."""
    freq = [0] * 256
    for v in top_coded:
        freq[v] += 1
    for v in bot_coded:
        freq[v] += 1
    return _lengths_from_freq(freq)


def _encode_field_payload(coded, pw, ph, lengths):
    """Huffman-encode one field using a precomputed shared length table."""
    codes = _canonical_codes(lengths)
    bw = _BitWriter()
    for v in coded:
        code, ln = codes[v]
        bw.write(code, ln)
    return bw.finish()


def encode_frame(planes, fourcc, width, height, slices, pred, interlaced,
                 rgb_decorr=False):
    """Encode three equal-size component arrays into a UtVideo packet."""
    work = [bytearray(p) for p in planes]
    if fourcc == b"ULRG" and rgb_decorr:
        g = work[1]
        for i in range(width * height):
            work[0][i] = (work[0][i] - g[i]) & 0xFF
            work[2][i] = (work[2][i] - g[i]) & 0xFF

    blobs = []
    consts = []
    for pno, plane in enumerate(work):
        if pno == 0 or fourcc == b"ULRG" or fourcc == b"ULY4":
            pw, ph = width, height
        elif fourcc == b"ULY0":
            pw, ph = (width + 1) // 2, (height + 1) // 2
        elif fourcc == b"ULY2":
            pw, ph = (width + 1) // 2, height
        field_h = ph // 2
        if interlaced:
            top, bottom = _split_fields(plane, pw, ph)
            # Each field is predicted independently as a single-slice plane.
            top_coded = _predict_plane(top, pw, field_h, 1, pred)
            bot_coded = _predict_plane(bottom, pw, field_h, 1, pred)
            lengths = _shared_field_lengths(top_coded, bot_coded)
            active = [ln for ln in lengths if ln not in (0, 255)]
            if len(active) == 1:
                # Constant across both fields: empty slice payloads.
                blob = bytes(lengths) + struct.pack("<2I", 0, 0)
                consts.append(next(s for s in range(256)
                                   if lengths[s] != 255))
            else:
                top_data = _encode_field_payload(top_coded, pw, field_h,
                                                 lengths)
                bot_data = _encode_field_payload(bot_coded, pw, field_h,
                                                 lengths)
                ends = (len(top_data), len(top_data) + len(bot_data))
                blob = (bytes(lengths) + struct.pack("<2I", *ends)
                        + top_data + bot_data)
                consts.append(None)
        else:
            blob, const = _encode_plane(plane, pw, ph, slices, pred)
            consts.append(const)
        blobs.append(blob)

    frame_info = (pred << 8) | (1 if rgb_decorr else 0)
    return b"".join(blobs) + struct.pack("<I", frame_info)


def wrap_utvf(fourcc, width, height, slices, interlaced, packets):
    flags = ((slices - 1) << 24) | (0x800 if interlaced else 0)
    out = bytearray(MAGIC + fourcc)
    out += struct.pack("<HHII", width, height, flags, len(packets))
    for pkt in packets:
        out += struct.pack("<I", len(pkt)) + pkt
    return bytes(out)


def gradient_image(width, height, seed):
    vals = bytearray(width * height)
    for y in range(height):
        for x in range(width):
            vals[y * width + x] = (x * 7 + y * 13 + seed) & 0xFF
    return vals


class UtvTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "ulrg_median.utvf").read_bytes())
        self.assertEqual(r["fourcc"], "ULRG")
        self.assertEqual(len(r["frames"]), 2)
        # Frame 0 contains a deliberately damaged slice and must be isolated.
        self.assertFalse(r["frames"][0]["ok"])
        self.assertIn("truncated", r["frames"][0]["error"])
        self.assertIsNotNone(r["frames"][0]["crc32"])
        # Frame 1 is intact.
        self.assertTrue(r["frames"][1]["ok"])
        self.assertNotIn("error", r["frames"][1])

    def test_uly0_interlaced_example(self):
        r = parse((EX / "uly0_interlaced.utvf").read_bytes())
        self.assertEqual(r["fourcc"], "ULY0")
        self.assertTrue(r["interlaced"])
        self.assertEqual(len(r["frames"]), 1)
        self.assertTrue(r["frames"][0]["ok"])

    def test_bad_magic(self):
        with self.assertRaises(UtvError):
            parse(b"NOPE" + b"\x00" * 20)

    def test_truncated_header(self):
        with self.assertRaises(UtvError):
            parse(b"UTVF" + b"\x00" * 10)

    def test_unsupported_fourcc(self):
        buf = b"UTVF" + b"NOPE" + b"\x00" * 12
        with self.assertRaises(UtvError):
            parse(buf)

    # ------------------------------------------------------------------ #
    # Round-trip coverage across prediction modes and codecs.            #
    # ------------------------------------------------------------------ #
    def _round_trip(self, fourcc, width, height, pred, interlaced=False,
                    rgb_decorr=False):
        if fourcc == b"ULY0":
            cw, ch = (width + 1) // 2, (height + 1) // 2
        elif fourcc == b"ULY2":
            cw, ch = (width + 1) // 2, height
        else:
            cw, ch = width, height
        y = gradient_image(width, height, 11)
        u = gradient_image(cw, ch, 23)
        v = gradient_image(cw, ch, 47)
        planes = [y, u, v]
        if fourcc == b"ULRG":
            planes = [gradient_image(width, height, s) for s in (5, 9, 17)]
        pkt = encode_frame(planes, fourcc, width, height, 2, pred,
                           interlaced, rgb_decorr)
        stream = wrap_utvf(fourcc, width, height, 2, interlaced, [pkt])
        result = parse(stream)
        self.assertTrue(result["frames"][0]["ok"], result["frames"][0])
        raw, _ = _decode_for_check(stream)
        if fourcc == b"ULRG":
            for pno, plane in enumerate(planes):
                got = raw[pno::3]
                self.assertEqual(bytes(got), bytes(plane))
        else:
            offset = 0
            for pno, plane in enumerate(planes):
                n = len(plane)
                self.assertEqual(raw[offset:offset + n], bytes(plane))
                offset += n

    def test_round_trip_pred_modes_uly4(self):
        for pred in (PRED_NONE, PRED_LEFT, PRED_GRADIENT, PRED_MEDIAN):
            self._round_trip(b"ULY4", 16, 12, pred)

    def test_round_trip_ulrg_with_decorrelation(self):
        self._round_trip(b"ULRG", 16, 12, PRED_MEDIAN, rgb_decorr=True)
        self._round_trip(b"ULRG", 16, 12, PRED_LEFT, rgb_decorr=False)

    def test_round_trip_uly2_subsampling(self):
        self._round_trip(b"ULY2", 16, 10, PRED_GRADIENT)

    def test_round_trip_uly0_subsampling(self):
        self._round_trip(b"ULY0", 16, 16, PRED_MEDIAN)

    def test_round_trip_interlaced_uly0(self):
        self._round_trip(b"ULY0", 16, 16, PRED_MEDIAN, interlaced=True)

    def test_round_trip_interlaced_uly4(self):
        self._round_trip(b"ULY4", 16, 8, PRED_LEFT, interlaced=True)

    def test_constant_plane(self):
        width = height = 8
        y = bytearray([42]) * 64
        u = gradient_image(4, 4, 3)
        v = bytearray([200]) * 16
        pkt = encode_frame([y, u, v], b"ULY0", width, height, 1,
                           PRED_NONE, False)
        result = parse(wrap_utvf(b"ULY0", width, height, 1, False, [pkt]))
        self.assertTrue(result["frames"][0]["ok"])

    def test_interlaced_constant_plane(self):
        width = height = 8
        planes = [bytearray([7]) * 64,
                  gradient_image(width, height, 2),
                  bytearray([99]) * 64]
        pkt = encode_frame(planes, b"ULY4", width, height, 2, PRED_NONE,
                           True)
        result = parse(wrap_utvf(b"ULY4", width, height, 2, True, [pkt]))
        self.assertTrue(result["frames"][0]["ok"], result["frames"][0])
        raw, _ = _decode_for_check(
            wrap_utvf(b"ULY4", width, height, 2, True, [pkt]))
        self.assertEqual(raw[:64], bytes(planes[0]))

    def test_in_slice_truncation_is_isolated(self):
        # A structurally valid frame whose entropy bits are cut short must be
        # flagged on that frame only, with the next frame still decoding.
        width = height = 8
        good = [gradient_image(width, height, s) for s in (1, 2, 3)]
        pkt_good = encode_frame(good, b"ULY4", width, height, 1, PRED_LEFT,
                                False)
        # Build a table with real symbols then a slice that ends too early.
        base = bytearray(pkt_good)
        base[256:260] = struct.pack("<I", 2)  # claim only 2 bytes of data
        pkt_bad = bytes(base[:260 + 2]) + struct.pack("<I", 0)
        stream = wrap_utvf(b"ULY4", width, height, 1, False,
                           [pkt_bad, pkt_good])
        result = parse(stream)
        self.assertFalse(result["frames"][0]["ok"])
        self.assertIn("truncated", result["frames"][0]["error"])
        self.assertTrue(result["frames"][1]["ok"])

    def test_chroma_dimension_validation(self):
        # Odd width is illegal for 4:2:0 / 4:2:2.
        bad = wrap_utvf(b"ULY0", 15, 16, 1, False, [])
        with self.assertRaises(UtvError):
            parse(bad)
        bad2 = wrap_utvf(b"ULY2", 15, 16, 1, False, [])
        with self.assertRaises(UtvError):
            parse(bad2)

    def test_bad_frame_is_isolated(self):
        width = height = 8
        good = [gradient_image(width, height, s) for s in (1, 2, 3)]
        pkt_good = encode_frame(good, b"ULY4", width, height, 1, PRED_LEFT,
                                False)
        # Corrupt packet: valid-looking header but a slice offset past EOF.
        pkt_bad = b"\xff" * 256 + struct.pack("<I", 9999) + b"\x00" * 8
        stream = wrap_utvf(b"ULY4", width, height, 1, False,
                           [pkt_bad, pkt_good])
        result = parse(stream)
        self.assertEqual(len(result["frames"]), 2)
        self.assertFalse(result["frames"][0]["ok"])
        self.assertIn("error", result["frames"][0])
        self.assertTrue(result["frames"][1]["ok"])


def _decode_for_check(stream):
    from utvkit.utv import _decode_frame
    width, height, flags, fc = struct.unpack_from("<HHII", stream, 8)
    slices = ((flags >> 24) & 0xFF) + 1
    interlaced = bool(flags & 0x800)
    pos = 20
    fsize = struct.unpack_from("<I", stream, pos)[0]
    pkt = stream[pos + 4:pos + 4 + fsize]
    raw, _ = _decode_frame(pkt, stream[4:8], width, height, slices, interlaced)
    return raw, None


if __name__ == "__main__":
    unittest.main()
