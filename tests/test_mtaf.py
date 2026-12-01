import struct
import unittest
import zlib
from pathlib import Path

from mtafkit.mtaf import (
    MTAF_INDEX_TABLE,
    MTAF_STEP_TABLE,
    MtafError,
    _expand_nibble,
    parse,
)

EX_DIR = Path(__file__).resolve().parent.parent / "examples"
MAGIC = b"MTAFSTRM"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------

def pair_header(pred_left, idx_left, pred_right, idx_right, reserved=b"\x00" * 8):
    """Build one 16-byte channel-pair block header."""
    return (
        struct.pack("<hH", pred_left, idx_left)
        + struct.pack("<hH", pred_right, idx_right)
        + reserved
    )


def build_packet(channels, planes, states):
    """Build a raw ADPCM_MTAF packet as a sequence of per-pair blocks.

    ``planes`` is one nibble-data byte string per channel (a contiguous
    low-nibble-first plane); ``states`` is one ``(predictor, index)``
    initial state per channel.
    """
    assert channels in (2, 4, 6, 8)
    assert len(planes) == channels and len(states) == channels
    plane_len = len(planes[0])
    assert all(len(plane) == plane_len for plane in planes)

    blocks = []
    for pair in range(channels // 2):
        c0, c1 = pair * 2, pair * 2 + 1
        header = pair_header(states[c0][0], states[c0][1],
                             states[c1][0], states[c1][1])
        blocks.append(header + planes[c0] + planes[c1])
    return b"".join(blocks)


def build_container(channels, packets, rate=48000, flags=0, packet_count=None):
    """Frame raw packets into an MTAFSTRM container."""
    count = len(packets) if packet_count is None else packet_count
    header = MAGIC + struct.pack("<HBBI", rate, channels, flags, count)
    framed = b"".join(struct.pack("<I", len(packet)) + packet for packet in packets)
    return header + framed


def zero_plane_container(channels, predictors, plane_bytes=b"\x00"):
    """A single-packet container whose channels start at ``predictors``.

    A zero plane decodes to the initial predictor (nibble 0 with index 0
    contributes a zero difference), so the interleaved output is the
    predictor sequence repeated for every decoded sample frame.
    """
    states = [(pred, 0) for pred in predictors]
    planes = [plane_bytes for _ in range(channels)]
    packet = build_packet(channels, planes, states)
    return build_container(channels, [packet])


# ---------------------------------------------------------------------------
# Shipped example streams (golden vectors for the corrected native decode)
# ---------------------------------------------------------------------------

class TestShippedExamples(unittest.TestCase):
    def test_examples_parse(self):
        files = sorted(EX_DIR.glob("*.mtafa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (2, 4, 6, 8))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_stereo_golden_vector(self):
        res = parse((EX_DIR / "mtaf_stereo.mtafa").read_bytes())
        self.assertEqual(res["channels"], 2)
        self.assertEqual(res["sample_rate"], 48000)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 32)
        self.assertEqual(res["peak"], 1060)
        # Hand-verified low-nibble-first planar decode with the 32-stage
        # table and per-pair block header at packet offset 0.
        self.assertEqual(
            res["first_samples"],
            [0, -32, 2, -108, 6, -207, 12, -354],
        )
        self.assertEqual(res["crc32"], "91128532")

    def test_quad_golden_vector(self):
        res = parse((EX_DIR / "mtaf_quad.mtafa").read_bytes())
        self.assertEqual(res["channels"], 4)
        self.assertEqual(res["sample_rate"], 44100)
        self.assertEqual(res["packets"], 1)
        self.assertEqual(res["samples"], 24)
        self.assertEqual(res["peak"], 940)
        # The second channel-pair header lives at block stride 40
        # (offset 40 inside the packet), not at the contiguous offset 16.
        self.assertEqual(
            res["first_samples"],
            [0, -43, 13, 4, 2, -146, 43, -31],
        )
        self.assertEqual(res["crc32"], "10c1b1dc")

    def test_bytearray_input_matches_bytes(self):
        raw = (EX_DIR / "mtaf_stereo.mtafa").read_bytes()
        self.assertEqual(parse(bytearray(raw))["crc32"], parse(raw)["crc32"])


# ---------------------------------------------------------------------------
# Decoder semantics: table, nibble order, planar blocking, interleaving
# ---------------------------------------------------------------------------

class TestDecoderSemantics(unittest.TestCase):
    def test_table_is_32_stage(self):
        self.assertEqual(len(MTAF_STEP_TABLE), 32)
        self.assertEqual(MTAF_STEP_TABLE[0], 7)
        self.assertEqual(MTAF_STEP_TABLE[-1], 143)
        self.assertEqual(len(MTAF_INDEX_TABLE), 16)
        # The table must be monotonic (the IMA-derived multiplier ramp).
        self.assertEqual(
            list(MTAF_STEP_TABLE), sorted(MTAF_STEP_TABLE)
        )

    def test_low_nibble_first_order(self):
        # ch0 plane byte 0x10 packs nibbles [0, 1] low-first; with state
        # (predictor=0, index=0) they decode to samples [0, 2].  A
        # high-nibble-first decoder would yield [2, 2] instead.
        packet = build_packet(
            channels=2,
            planes=[b"\x10", b"\x00"],
            states=[(0, 0), (0, 0)],
        )
        res = parse(build_container(2, [packet]))
        self.assertEqual(res["samples"], 2)
        self.assertEqual(res["first_samples"], [0, 0, 2, 0])

    def test_planar_planes_are_channel_contiguous(self):
        # Distinct per-channel planes with distinctive nibble ramps.
        # ch0 starts at (0,0) and its first byte 0x10 gives 0 then 2;
        # ch1 starts at (100,0) and a zero plane keeps 100.
        packet = build_packet(
            channels=2,
            planes=[b"\x10", b"\x00"],
            states=[(0, 0), (100, 0)],
        )
        res = parse(build_container(2, [packet]))
        # frames: (ch0=0, ch1=100), (ch0=2, ch1=100)
        self.assertEqual(res["first_samples"], [0, 100, 2, 100])

    def test_channel_pair_header_offsets_for_quad(self):
        # Four channels, one zero byte per plane.  Predictors are unique;
        # the second pair header is at block stride 18 (16 hdr + 2 data),
        # i.e. packet offset 18, so a contiguous 16-byte-stride parser
        # would read pair 1's state from pair 0's data and fail this.
        res = parse(zero_plane_container(4, [100, 200, 300, 400]))
        self.assertEqual(res["channels"], 4)
        self.assertEqual(res["samples"], 2)
        self.assertEqual(
            res["first_samples"],
            [100, 200, 300, 400, 100, 200, 300, 400],
        )

    def test_channel_boundaries_six_and_eight(self):
        for channels, predictors in (
            (6, [10, 20, 30, 40, 50, 60]),
            (8, [1, 2, 3, 4, 5, 6, 7, 8]),
        ):
            with self.subTest(channels=channels):
                res = parse(zero_plane_container(channels, predictors))
                self.assertEqual(res["channels"], channels)
                # One plane byte -> two nibbles -> two samples per channel.
                self.assertEqual(res["samples"], 2)
                # First decoded frame is exactly the initial predictors.
                self.assertEqual(res["first_samples"][:channels], predictors)
                # The first 8 interleaved slots cover frame 0 plus the
                # start of frame 1 when there are fewer than 8 channels.
                expected_first8 = (
                    predictors + predictors[: max(0, 8 - channels)]
                )
                self.assertEqual(res["first_samples"], expected_first8)

    def test_larger_plane_sample_count_and_interleave(self):
        # Two plane bytes per channel => four nibbles => 4 samples/ch.
        packet = build_packet(
            channels=4,
            planes=[b"\x00\x00"] * 4,
            states=[(11, 0), (22, 0), (33, 0), (44, 0)],
        )
        res = parse(build_container(4, [packet]))
        self.assertEqual(res["samples"], 4)
        self.assertEqual(
            res["first_samples"],
            [11, 22, 33, 44, 11, 22, 33, 44],
        )

    def test_channels_do_not_crosstalk(self):
        # Each channel gets a plane with a distinct byte; verify the
        # interleaved stream can be de-interleaved into independent
        # per-channel sequences decoded from that channel's own state and
        # plane (this would catch channel/block-offset mixing).
        plane_bytes = [b"\x77", b"\x0f", b"\xaa", b"\x55"]
        states = [(0, 0), (0, 0), (0, 0), (0, 0)]
        packet = build_packet(4, plane_bytes, states)
        res = parse(build_container(4, [packet]))
        interleaved = res["first_samples"]  # first 8 = two frames of 4
        frame0 = interleaved[0:4]
        frame1 = interleaved[4:8]

        # ch0 plane 0x77 low nibble 7 with state (0,0):
        # diff = ((2*7+1)*7) >> 3 = 13, positive -> sample 13.
        self.assertEqual(frame0[0], 13)

        for channel, (plane, state) in enumerate(zip(plane_bytes, states)):
            st = list(state)
            s0 = _expand_nibble(st, plane[0] & 0x0F)  # low nibble first
            s1 = _expand_nibble(st, plane[0] >> 4)     # high nibble second
            self.assertEqual(frame0[channel], s0)
            self.assertEqual(frame1[channel], s1)

        # De-interleaving the whole stream must reproduce each plane's
        # independent decode, proving no channel crosstalk.
        planes = []
        for plane, state in zip(plane_bytes, states):
            st = list(state)
            decoded = []
            for byte in plane:
                decoded.append(_expand_nibble(st, byte & 0x0F))
                decoded.append(_expand_nibble(st, byte >> 4))
            planes.append(decoded)
        deinterleaved = [
            planes[channel][frame]
            for frame in range(2)
            for channel in range(4)
        ]
        self.assertEqual(interleaved, deinterleaved)

    def test_multiple_packets_accumulate_planes(self):
        packet_a = build_packet(2, [b"\x00", b"\x00"], [(10, 0), (20, 0)])
        packet_b = build_packet(2, [b"\x00", b"\x00"], [(30, 0), (40, 0)])
        container = build_container(2, [packet_a, packet_b])
        res = parse(container)
        self.assertEqual(res["packets"], 2)
        # Each packet contributes 2 samples per channel.
        self.assertEqual(res["samples"], 4)
        # Packet A frame 0 first, then packet B state resets.
        self.assertEqual(res["first_samples"], [10, 20, 10, 20, 30, 40, 30, 40])
        expected_pcm = struct.pack(
            "<8h", 10, 20, 10, 20, 30, 40, 30, 40
        )
        self.assertEqual(
            res["crc32"], f"{zlib.crc32(expected_pcm) & 0xFFFFFFFF:08x}"
        )

    def test_header_only_packet_yields_empty_stream(self):
        # A packet consisting solely of the pair header (zero data bytes)
        # is well-formed and contributes no samples.
        packet = pair_header(0, 0, 0, 0)  # 16 bytes, channels=2
        res = parse(build_container(2, [packet]))
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["peak"], 0)
        self.assertEqual(res["first_samples"], [])
        self.assertEqual(res["crc32"], "00000000")
        self.assertEqual(res["duration"], 0.0)

    def test_empty_container(self):
        res = parse(build_container(2, []))
        self.assertEqual(res["packets"], 0)
        self.assertEqual(res["samples"], 0)
        self.assertEqual(res["crc32"], "00000000")


# ---------------------------------------------------------------------------
# Container / packet validation
# ---------------------------------------------------------------------------

class TestValidation(unittest.TestCase):
    def assertRaisesMtaf(self, data):
        with self.assertRaises(MtafError):
            parse(data)

    def test_reject_bad_magic(self):
        with self.assertRaises(MtafError):
            parse(b"BADMAGIC" + b"\x00" * 16)

    def test_reject_short_header(self):
        self.assertRaisesMtaf(MAGIC + b"\x00" * 4)

    def test_reject_non_bytes(self):
        with self.assertRaises(MtafError):
            parse("not bytes")  # type: ignore[arg-type]

    def test_reject_zero_sample_rate(self):
        data = MAGIC + struct.pack("<HBBI", 0, 2, 0, 0)
        self.assertRaisesMtaf(data)

    def test_reject_unsupported_channel_counts(self):
        for channels in (0, 1, 3, 5, 9, 10, 16, 255):
            data = MAGIC + struct.pack("<HBBI", 48000, channels, 0, 0)
            with self.subTest(channels=channels):
                self.assertRaisesMtaf(data)

    def test_accept_supported_channel_counts(self):
        for channels in (2, 4, 6, 8):
            res = parse(zero_plane_container(channels, list(range(channels))))
            self.assertEqual(res["channels"], channels)

    def test_reject_nonzero_flags(self):
        data = MAGIC + struct.pack("<HBBI", 48000, 2, 1, 0)
        self.assertRaisesMtaf(data)
        data = MAGIC + struct.pack("<HBBI", 48000, 2, 0xFF, 0)
        self.assertRaisesMtaf(data)

    def test_reject_truncated_length_prefix(self):
        data = MAGIC + struct.pack("<HBBI", 48000, 2, 0, 1) + b"\x00\x00"
        self.assertRaisesMtaf(data)

    def test_reject_truncated_payload(self):
        data = (
            MAGIC
            + struct.pack("<HBBI", 48000, 2, 0, 1)
            + struct.pack("<I", 100)
            + b"\x00" * 3
        )
        self.assertRaisesMtaf(data)

    def test_reject_packet_smaller_than_pair_headers(self):
        packet = b"\x00" * 8  # needs 16 bytes for one pair
        data = build_container(2, [packet])
        self.assertRaisesMtaf(data)

    def test_reject_misaligned_packet_data_stereo(self):
        # 16 header bytes + 1 data byte -> (17-16) % 2 != 0.
        packet = b"\x00" * 17
        data = build_container(2, [packet])
        self.assertRaisesMtaf(data)

    def test_reject_misaligned_packet_data_quad(self):
        # 32 header bytes + 1 data byte -> (33-32) % 4 != 0.
        packet = b"\x00" * 33
        data = build_container(4, [packet])
        self.assertRaisesMtaf(data)

    def test_reject_trailing_bytes_after_packet(self):
        packet = build_packet(2, [b"\x00", b"\x00"], [(0, 0), (0, 0)])
        data = build_container(2, [packet]) + b"\xDE\xAD"
        self.assertRaisesMtaf(data)

    def test_reject_trailing_bytes_with_zero_packets(self):
        data = MAGIC + struct.pack("<HBBI", 48000, 2, 0, 0) + b"\x00"
        self.assertRaisesMtaf(data)

    def test_declared_packet_count_beyond_buffer(self):
        # Two packets declared but only one framed packet present.
        packet = build_packet(2, [b"\x00", b"\x00"], [(0, 0), (0, 0)])
        data = build_container(2, [packet], packet_count=2)
        self.assertRaisesMtaf(data)


class TestMtaf(unittest.TestCase):
    """Original scaffold tests, kept for backward compatibility."""

    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.mtafa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (2, 4, 6, 8))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(MtafError):
            parse(b"BADMAGIC" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
