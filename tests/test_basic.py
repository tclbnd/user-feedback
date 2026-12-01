import struct
import unittest
import zlib

from qpegkit.qpeg import QpegError, _decode_inter, _decode_intra, parse, Reader


def pack(w, h, pkts, pal=None):
    p = pal if pal is not None else bytes(768)
    return (b"QPEGSEQ0" + struct.pack("<HHH", w, h, len(pkts)) + p
            + b"".join(struct.pack("<I", len(k)) + k for k in pkts))


def pkt(delta, payload):
    return bytes(4) + bytes(128) + bytes([0, delta]) + payload


class BasicTests(unittest.TestCase):
    def test_short_copy_intra(self):
        pal = bytes([0, 0, 0, 10, 20, 30] + [0] * (768 - 6))
        packet = bytes(4) + bytes(128) + bytes([0, 0x10, 3, 1, 1, 1, 1, 0xFC])
        out = parse(pack(2, 2, [packet], pal))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["frames"][0]["crc32"], "%08x" % zlib.crc32(bytes([10, 20, 30]) * 4))

    def test_bad_magic(self):
        with self.assertRaises(QpegError):
            parse(b"NOTQPEG!" + bytes(800))

    def test_short_packet_threshold(self):
        # A packet is 4 header + 128 ctable + reserved + delta = 134 bytes
        # before the payload; a packet with no payload byte is not decodable.
        empty = pkt(0x10, b"")
        self.assertEqual(len(empty), 134)
        out = parse(pack(2, 2, [empty, pkt(0x10, bytes([0xFC]))]))
        self.assertEqual(out["frames"][0], {"ok": False, "kind": None, "crc32": None})
        self.assertTrue(out["frames"][1]["ok"])

    def test_intra_row_order_is_top_to_bottom(self):
        # Two runs of two pixels each, coded bottom row first.
        pic = _decode_intra(Reader(pkt(0x10, bytes([0xE1, 5, 0xE1, 9, 0xFC])), 134), 2, 2)
        self.assertEqual(list(pic), [9, 9, 5, 5])

    def test_inclusive_run_and_copy_counts(self):
        # Medium copy field 1 -> 2 pixels.
        pic = _decode_intra(Reader(pkt(0x10, bytes([0x80, 1, 7, 8, 0xFC])), 134), 4, 1)
        self.assertEqual(list(pic), [7, 8, 0, 0])
        # Long copy field 0 -> 1 pixel.
        pic = _decode_intra(Reader(pkt(0x10, bytes([0xC0, 0, 0, 6, 0xFC])), 134), 3, 1)
        self.assertEqual(list(pic), [6, 0, 0])
        # Long run field 0 -> 1 pixel, then short run field 0 -> 1 pixel.
        pic = _decode_intra(Reader(pkt(0x10, bytes([0xF8, 0, 0, 4, 0xE0, 3, 0xFC])), 134), 4, 1)
        self.assertEqual(list(pic), [4, 3, 0, 0])

    def test_inter_motion_compensation(self):
        prev = bytes([10, 11, 12, 13])
        # Motion op 0x81 -> 2 pixels, displacement (+1, 0).
        pic = _decode_inter(Reader(pkt(1, bytes([0x81, 1, 0])), 134), 4, 1, prev)
        self.assertEqual(list(pic), [11, 12, 12, 13])
        # Raw copy code 2 -> 3 coded pixels.
        pic = _decode_inter(Reader(pkt(1, bytes([2, 9, 8, 7])), 134), 4, 1, prev)
        self.assertEqual(list(pic), [9, 8, 7, 13])
        # Negative displacement is clamped at the picture border.
        pic = _decode_inter(Reader(pkt(1, bytes([0x81, 0xFB, 0])), 134), 4, 1, prev)
        self.assertEqual(list(pic), [10, 10, 12, 13])

    def test_inter_frame_in_stream(self):
        out = parse(pack(2, 2, [pkt(0x10, bytes([0xFC])), pkt(1, bytes([0xFC]))]))
        self.assertEqual([f["kind"] for f in out["frames"]], ["intra", "inter"])
        self.assertTrue(all(f["ok"] for f in out["frames"]))


if __name__ == "__main__":
    unittest.main()
