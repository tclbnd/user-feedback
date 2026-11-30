import struct
import unittest
from pathlib import Path

from lmlm4kit.lmlm4 import Lmlm4Error, parse


def make_packet(channel, frame_type, payload, size=None, pad=True):
    size = 8 + len(payload) if size is None else size
    packet = struct.pack(">HHI", channel, frame_type, size) + payload
    if pad:
        packet += b"\x00" * (-len(packet) % 512)
    return packet


class TestLmlm4(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.lmlm4")):
            res = parse(path.read_bytes())
            self.assertIn("video_crc32", res)

    def test_reject_empty(self):
        with self.assertRaises(Lmlm4Error):
            parse(b"")

    def test_example_statistics(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        mixed = parse((ex_dir / "mixed_av.lmlm4").read_bytes())
        self.assertEqual(mixed["streams"], 2)
        self.assertEqual(mixed["channels"], [0])
        self.assertEqual(
            (mixed["frames"], mixed["keyframes"], mixed["p_frames"], mixed["b_frames"]),
            (3, 1, 1, 1),
        )
        self.assertEqual(mixed["audio_frames"], 1)
        self.assertEqual(mixed["padding_bytes"], 1864)
        self.assertEqual((mixed["video_bytes"], mixed["audio_bytes"]), (88, 64))

        exact = parse((ex_dir / "exact_sector.lmlm4").read_bytes())
        self.assertEqual(exact["streams"], 2)
        self.assertEqual(exact["padding_bytes"], 316)
        self.assertEqual((exact["video_bytes"], exact["audio_bytes"]), (1520, 700))

    def test_single_packet(self):
        res = parse(make_packet(7, 0, b"\x00\x00\x01abc"))
        self.assertEqual(res["streams"], 1)
        self.assertEqual(res["channels"], [7])
        self.assertEqual(res["frames"], 1)
        self.assertEqual(res["keyframes"], 1)
        self.assertEqual(res["padding_bytes"], 498)

    def test_multiple_channels(self):
        data = make_packet(3, 0, b"\x00\x00\x01abc") + make_packet(1, 1, b"\x00\x00\x01de")
        self.assertEqual(parse(data)["channels"], [1, 3])

    def test_invalid_frame_types(self):
        for frame_type in (3, 5, 0xFFFF):
            with self.assertRaises(Lmlm4Error):
                parse(make_packet(0, frame_type, b"\x00\x00\x01abc"))

    def test_invalid_packet_sizes(self):
        for size in (0, 8, (1 << 20) + 1):
            with self.assertRaises(Lmlm4Error):
                parse(make_packet(0, 0, b"\x00\x00\x01abc", size=size))

    def test_missing_start_code(self):
        with self.assertRaises(Lmlm4Error):
            parse(make_packet(0, 0, b"\x01\x02\x03abc"))
        with self.assertRaises(Lmlm4Error):
            parse(make_packet(0, 4, b"\x00\x00abc"))

    def test_truncated_data(self):
        good = make_packet(0, 0, b"\x00\x00\x01abc")
        with self.assertRaises(Lmlm4Error):
            parse(good[:-1])  # truncated padding
        with self.assertRaises(Lmlm4Error):
            parse(struct.pack(">HHI", 0, 0, 600) + b"\x00\x00\x01")  # payload
        with self.assertRaises(Lmlm4Error):
            parse(good + b"\x00\x00")  # truncated next header


if __name__ == "__main__":
    unittest.main()
