import os
import random
import struct
import unittest
import zlib

from iv2kit.iv2 import Iv2Error, decode_frame, parse
from iv2kit.tables import IR2_DELTA_TABLES, IR2_TAB

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# Bitstream writer: reverse of iv2.LeBits, using the canonical VLC table.
# ---------------------------------------------------------------------------

def _build_encoder():
    code = 0
    enc = {}
    for sym, length in IR2_TAB:
        raw = code >> (32 - length)
        rev = 0
        for b in range(length):
            if raw & (1 << (length - 1 - b)):
                rev |= 1 << b
        enc[sym] = (rev, length)
        code += 1 << (32 - length)
    return enc


ENC = _build_encoder()


class BitWriter:
    def __init__(self):
        self.acc = 0
        self.nbits = 0
        self.buf = bytearray()

    def put(self, sym):
        code, length = ENC[sym]
        self.acc |= code << self.nbits
        self.nbits += length
        while self.nbits >= 8:
            self.buf.append(self.acc & 0xFF)
            self.acc >>= 8
            self.nbits -= 8

    def finish(self):
        if self.nbits:
            self.buf.append(self.acc & 0xFF)
        return bytes(self.buf)


def tokens(events):
    # ("d", symbol) writes one delta pair; ("s", run) writes a skip marker.
    return [v if kind == "d" else 0x7F + v // 2 for kind, v in events]


def make_packet(intra, plane_events, ltab=0, ctab=1):
    header = bytearray(48)
    header[18] = 1 if intra else 0
    header[0x22] = (ltab & 3) | ((ctab & 3) << 2)
    bw = BitWriter()
    for rows in plane_events:
        for row in rows:
            for sym in tokens(row):
                bw.put(sym)
    return bytes(header) + bw.finish()


def make_stream(width, height, packets):
    out = b"IR2VID00" + struct.pack("<HHH", width, height, len(packets))
    for pkt in packets:
        out += struct.pack("<I", len(pkt)) + pkt
    return out


def fresh_planes(width, height):
    cw, ch = width >> 2, height >> 2
    return [bytearray(width * height),
            bytearray(cw * ch), bytearray(cw * ch)]


# Independent reference decoder, written straight from the Indeo 2 spec.
def reference_decode(plane_events, dims, tables, refs, intra):
    decoded = []
    for rows, (w, h), tab, ref in zip(plane_events, dims, tables, refs):
        dst = bytearray(w * h)
        for row, events in enumerate(rows):
            base = row * w
            predictor = 0
            x = 0
            for kind, value in events:
                if kind == "d":
                    predictor = (predictor + tab[value * 2]) & 0xFF
                    dst[base + x] = predictor
                    x += 1
                    predictor = (predictor + tab[value * 2 + 1]) & 0xFF
                    dst[base + x] = predictor
                    x += 1
                else:
                    run = value
                    if row == 0:
                        if not intra:
                            dst[base + x:base + x + run] = ref[base + x:base + x + run]
                    else:
                        src = base - w + x
                        dst[base + x:base + x + run] = dst[src:src + run]
                    x += run
        decoded.append(dst)
    return decoded


def random_rows(rng, width, intra, first_row):
    rows, x = [], 0
    while x < width:
        room = width - x
        if room >= 2 and rng.choice(("d", "s")) == "d":
            rows.append(("d", rng.randint(1, 0x7F)))
            x += 2
        else:
            max_run = (room // 2) * 2
            if max_run >= 2:
                run = rng.randrange(2, max_run + 1, 2)
                rows.append(("s", run))
                x += run
            else:
                rows.append(("d", rng.randint(1, 0x7F)))
                x += 2
    return rows


class BasicTests(unittest.TestCase):
    def test_short_packet_rejected_per_frame(self):
        data = b"IR2VID00" + struct.pack("<HHH", 8, 8, 1) + struct.pack("<I", 20) + bytes(20)
        out = parse(data)
        self.assertFalse(out["frames"][0]["ok"])

    def test_bad_magic(self):
        with self.assertRaises(Iv2Error):
            parse(b"NOTIV2!!" + bytes(16))

    def test_dimensions_validated(self):
        for w, h in ((7, 8), (8, 7), (10, 8), (8, 10)):
            with self.assertRaises(Iv2Error):
                parse(b"IR2VID00" + struct.pack("<HHH", w, h, 1))

    def test_truncated_frame_table_and_payload(self):
        with self.assertRaises(Iv2Error):
            parse(b"IR2VID00" + struct.pack("<HHH", 8, 8, 1) + b"\x10\x00")
        good = make_packet(True, [[[("d", 1)]] , [[("d", 1)]], [[("d", 1)]]])
        # header claims more bytes than the file actually holds
        data = b"IR2VID00" + struct.pack("<HHH", 8, 8, 1) + struct.pack("<I", len(good) + 5) + good
        with self.assertRaises(Iv2Error):
            parse(data)


class IntraTests(unittest.TestCase):
    def test_horizontal_delta_and_vertical_row_copy(self):
        # 8x8 luma: row 0 = delta, delta, skip(4); rows 1..7 copy row above.
        luma = [[("d", 1), ("d", 2), ("s", 4)]] + [[("s", 8)] for _ in range(7)]
        # 2x2 chroma: one delta pair per row.
        chroma_u = [[("d", 3)], [("d", 4)]]
        chroma_v = [[("d", 5)], [("d", 6)]]
        pkt = make_packet(True, [luma, chroma_u, chroma_v])
        planes = fresh_planes(8, 8)
        info = decode_frame(pkt, 8, 8, planes)
        self.assertTrue(info["ok"])
        self.assertEqual(info["kind"], "intra")

        tab = IR2_DELTA_TABLES[0]
        row0 = [tab[2], (tab[2] + tab[3]) & 0xFF,
                (tab[2] + tab[3] + tab[4]) & 0xFF,
                (tab[2] + tab[3] + tab[4] + tab[5]) & 0xFF,
                0, 0, 0, 0]
        y, u, v = planes
        for r in range(8):
            self.assertEqual(list(y[r * 8:(r + 1) * 8]), row0)
        ctab = IR2_DELTA_TABLES[1]
        self.assertEqual(list(u), [ctab[6], (ctab[6] + ctab[7]) & 0xFF,
                                   ctab[8], (ctab[8] + ctab[9]) & 0xFF])
        self.assertEqual(list(v), [ctab[10], (ctab[10] + ctab[11]) & 0xFF,
                                   ctab[12], (ctab[12] + ctab[13]) & 0xFF])

        blob = bytes(y) + bytes(u) + bytes(v)
        self.assertEqual(info["crc32"], "%08x" % zlib.crc32(blob))

    def test_chroma_planes_keep_yuv_order(self):
        # Distinct streams for U and V must not be swapped on output.
        luma = [[("d", 1), ("d", 2), ("s", 4)] for _ in range(8)]
        chroma_u = [[("d", 7)], [("d", 7)]]
        chroma_v = [[("d", 8)], [("d", 8)]]
        pkt = make_packet(True, [luma, chroma_u, chroma_v], ctab=2)
        planes = fresh_planes(8, 8)
        decode_frame(pkt, 8, 8, planes)
        tab = IR2_DELTA_TABLES[2]
        u_expect = [tab[14], (tab[14] + tab[15]) & 0xFF] * 2
        v_expect = [tab[16], (tab[16] + tab[17]) & 0xFF] * 2
        self.assertEqual(list(planes[1]), u_expect)
        self.assertEqual(list(planes[2]), v_expect)
        self.assertNotEqual(list(planes[1]), list(planes[2]))


class InterTests(unittest.TestCase):
    def _reference_planes(self):
        width, height = 8, 8
        planes = fresh_planes(width, height)
        planes[0][:] = bytes((i * 7) & 0xFF for i in range(width * height))
        planes[1][:] = bytes((i * 31 + 4) & 0xFF for i in range(4))
        planes[2][:] = bytes((i * 47 + 9) & 0xFF for i in range(4))
        return planes

    def test_first_row_skip_continues_reference_pixels(self):
        planes = self._reference_planes()
        refs = [bytearray(p) for p in planes]
        # Only the first row of each plane is skipped; below it the row-copy
        # predictor repeats the freshly built first row.
        luma = [[("s", 8)]] + [[("s", 8)] for _ in range(7)]
        cu = [[("s", 2)], [("s", 2)]]
        cv = [[("s", 2)], [("s", 2)]]
        pkt = make_packet(False, [luma, cu, cv])
        info = decode_frame(pkt, 8, 8, planes)
        self.assertTrue(info["ok"])
        self.assertEqual(info["kind"], "inter")
        y, u, v = planes
        # First row comes straight from the reference frame.
        self.assertEqual(list(y[:8]), list(refs[0][:8]))
        self.assertEqual(list(u[:2]), list(refs[1][:2]))
        self.assertEqual(list(v[:2]), list(refs[2][:2]))
        # Every later row repeats the first row of the current frame.
        for r in range(1, 8):
            self.assertEqual(list(y[r * 8:(r + 1) * 8]), list(y[:8]))
        self.assertEqual(list(u[2:]), list(u[:2]))
        self.assertEqual(list(v[2:]), list(v[:2]))

    def test_scaled_deltas_build_on_row_and_reference(self):
        planes = self._reference_planes()
        refs = [bytearray(p) for p in planes]
        # row 0: skip(2) from reference, then three delta pairs.
        luma = [[("s", 2), ("d", 20), ("d", 21), ("d", 22)]] + [[("s", 8)] for _ in range(7)]
        cu = [[("s", 2)], [("d", 20)]]
        cv = [[("d", 20)], [("s", 2)]]
        pkt = make_packet(False, [luma, cu, cv])
        info = decode_frame(pkt, 8, 8, planes)
        self.assertTrue(info["ok"])
        tab = IR2_DELTA_TABLES[0]
        y = planes[0]
        # row 0 first two pixels come straight from the reference
        self.assertEqual(y[0], refs[0][0])
        self.assertEqual(y[1], refs[0][1])
        self.assertEqual(y[2], tab[40])
        self.assertEqual(y[3], (tab[40] + tab[41]) & 0xFF)
        self.assertEqual(y[4], (tab[40] + tab[41] + tab[42]) & 0xFF)
        self.assertEqual(y[5], (y[4] + tab[43]) & 0xFF)
        self.assertEqual(y[6], (y[5] + tab[44]) & 0xFF)
        self.assertEqual(y[7], (y[6] + tab[45]) & 0xFF)
        # rows 1..7 repeat row 0 via the vertical row-copy prediction
        for r in range(1, 8):
            self.assertEqual(list(y[r * 8:(r + 1) * 8]), list(y[:8]))
        # U row 0 copied from reference; row 1 delta pair (chroma delta table)
        ctab = IR2_DELTA_TABLES[1]
        self.assertEqual(list(planes[1][:2]), list(refs[1][:2]))
        self.assertEqual(list(planes[1][2:]), [ctab[40], (ctab[40] + ctab[41]) & 0xFF])
        # V row 0 delta pair; row 1 copied from the freshly built row 0
        self.assertEqual(list(planes[2][:2]), [ctab[40], (ctab[40] + ctab[41]) & 0xFF])
        self.assertEqual(list(planes[2][2:]), list(planes[2][:2]))

    def test_inter_after_intra_uses_persistent_planes(self):
        width = height = 8
        luma_i = [[("d", 1), ("d", 2), ("s", 4)]] + [[("s", 8)] for _ in range(7)]
        intra = make_packet(True, [luma_i, [[("d", 3)]] * 2, [[("d", 5)]] * 2])
        luma_p = [[("s", 8)] for _ in range(8)]
        inter = make_packet(False, [luma_p, [[("s", 2)]] * 2, [[("s", 2)]] * 2])
        out = parse(make_stream(width, height, [intra, inter]))
        self.assertTrue(all(f["ok"] for f in out["frames"]))
        self.assertEqual([f["kind"] for f in out["frames"]], ["intra", "inter"])


class CorruptionTests(unittest.TestCase):
    def _valid_luma_rows(self):
        return [[("d", 1)] for _ in range(8)]

    def test_truncated_bitstream_rejected_and_refs_untouched(self):
        pkt = make_packet(True, [self._valid_luma_rows(),
                                 [[("d", 1)]] * 2, [[("d", 1)]] * 2])
        planes = fresh_planes(8, 8)
        before = [bytes(p) for p in planes]
        with self.assertRaises(Iv2Error):
            decode_frame(pkt[:-1], 8, 8, planes)
        self.assertEqual([bytes(p) for p in planes], before)
        # And at stream level the frame is simply marked not-ok.
        data = make_stream(8, 8, [pkt[:-1]])
        self.assertFalse(parse(data)["frames"][0]["ok"])

    def test_row_overrun_skip_rejected(self):
        # A 6-pixel skip plus a delta pair overshoots an 8-pixel row.
        bad = [[("s", 6), ("d", 1)]] + self._valid_luma_rows()[1:]
        pkt = make_packet(True, [bad, [[("d", 1)]] * 2, [[("d", 1)]] * 2])
        with self.assertRaises(Iv2Error):
            decode_frame(pkt, 8, 8, fresh_planes(8, 8))

    def test_garbage_bits_rejected(self):
        pkt = bytearray(make_packet(True, [self._valid_luma_rows(),
                                           [[("d", 1)]] * 2, [[("d", 1)]] * 2]))
        pkt[48] ^= 0xFF  # flip every bit of the first VLC code word
        with self.assertRaises(Iv2Error):
            decode_frame(bytes(pkt), 8, 8, fresh_planes(8, 8))

    def test_header_only_packet_rejected(self):
        with self.assertRaises(Iv2Error):
            decode_frame(bytes(48), 8, 8, fresh_planes(8, 8))

    def test_invalid_chroma_table_index_rejected(self):
        pkt = bytearray(49)
        pkt[0x22] = 0x10  # chroma table index 4 is out of range
        with self.assertRaises(Iv2Error):
            decode_frame(bytes(pkt), 8, 8, fresh_planes(8, 8))


class SampleClipTests(unittest.TestCase):
    def test_key_and_delta_clips(self):
        with open(os.path.join(HERE, "examples", "key_clip.iv2"), "rb") as fh:
            key = parse(fh.read())
        with open(os.path.join(HERE, "examples", "delta_clip.iv2"), "rb") as fh:
            delta = parse(fh.read())
        self.assertEqual((key["width"], key["height"]), (8, 8))
        self.assertEqual([f["kind"] for f in key["frames"]], ["intra"])
        self.assertEqual([f["kind"] for f in delta["frames"]], ["intra", "inter"])
        self.assertTrue(all(f["ok"] for f in key["frames"]))
        self.assertTrue(all(f["ok"] for f in delta["frames"]))
        # identical intra packets must hash identically
        self.assertEqual(key["frames"][0]["crc32"], delta["frames"][0]["crc32"])
        self.assertNotEqual(delta["frames"][1]["crc32"], delta["frames"][0]["crc32"])
        self.assertRegex(key["frames"][0]["crc32"], r"^[0-9a-f]{8}$")


class PropertyTests(unittest.TestCase):
    def test_randomized_matches_reference_decoder(self):
        rng = random.Random(20261202)
        for _ in range(120):
            width = rng.choice((8, 16, 24))
            height = rng.choice((8, 12, 16))
            cw, ch = width >> 2, height >> 2
            ltab, ctab = rng.randrange(4), rng.randrange(4)
            intra = rng.choice((True, False))
            dims = ((width, height), (cw, ch), (cw, ch))
            refs = [bytearray(rng.randrange(256) for _ in range(w * h)) for w, h in dims]
            events = [
                [random_rows(rng, w, intra, row == 0) for row in range(h)]
                for w, h in dims
            ]
            pkt = make_packet(intra, events, ltab, ctab)
            expected = reference_decode(
                events, dims,
                (IR2_DELTA_TABLES[ltab], IR2_DELTA_TABLES[ctab], IR2_DELTA_TABLES[ctab]),
                [bytearray(r) for r in refs], intra)
            planes = [bytearray(r) for r in refs]
            info = decode_frame(pkt, width, height, planes)
            self.assertTrue(info["ok"])
            self.assertEqual(info["kind"], "intra" if intra else "inter")
            for got, want in zip(planes, expected):
                self.assertEqual(bytes(got), bytes(want))

    def test_every_truncated_prefix_is_rejected(self):
        rng = random.Random(7)
        width, height = 16, 12
        cw, ch = width >> 2, height >> 2
        dims = ((width, height), (cw, ch), (cw, ch))
        events = [[random_rows(rng, w, True, row == 0) for row in range(h)] for w, h in dims]
        full = make_packet(True, events)
        for cut in range(48, len(full)):
            with self.assertRaises(Iv2Error):
                decode_frame(full[:cut], width, height, fresh_planes(width, height))


if __name__ == "__main__":
    unittest.main()
