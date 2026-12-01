import json
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

from gsmkit.gsm import (
    GSM_BLOCK_SIZE,
    MS_DEFAULT_BLOCK,
    MS_BLOCK_MAX,
    MS_BLOCK_MIN,
    MS_BLOCK_STEP,
    BitReader,
    GsmDecoder,
    GsmError,
    decode_container,
    ms_apcm_mode,
    parse,
)

ROOT = Path(__file__).resolve().parents[1]
STD_FILE = ROOT / "examples" / "voice_std.gsm"
MS_FILE = ROOT / "examples" / "voice_ms.gsm"

# Regression golden values produced by the reference implementation in this
# tree for the two shipped, hand-built sample recordings.
EXPECTED_STD_CRC = "75c6d6a6"
EXPECTED_MS_CRC = "6ceef19c"


def pack(ms, ba, rate, pkts):
    return (b"GSM0610A" + struct.pack("<BBHI", ms, ba, rate, len(pkts))
            + b"".join(struct.pack("<I", len(p)) + p for p in pkts))


def pattern_packet(n, seed=0x50, step=0x13):
    """Arithmetic byte pattern used by the shipped MS fixture generator."""
    return bytes((seed + k * step) & 0xFF for k in range(n))


def read_packets(path):
    data = Path(path).read_bytes()
    _ms, _ba, _rate, count = struct.unpack_from("<BBHI", data, 8)
    pos = 16
    packets = []
    for _ in range(count):
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        packets.append(data[pos:pos + n])
        pos += n
    return data, packets


def assert_pcm_contract(testcase, samples):
    for v in samples:
        testcase.assertIsInstance(v, int)
        testcase.assertGreaterEqual(v, -32768)
        testcase.assertLessEqual(v, 32767)
        # The output stage clears the three low bits.
        testcase.assertEqual(v & 0x0007, 0)


class BasicTests(unittest.TestCase):
    def test_zero_packets(self):
        out = parse(pack(0, 33, 8000, []))
        self.assertEqual(out["samples"], 0)
        self.assertEqual(out["head"], [])
        self.assertEqual(out["tail"], [])
        self.assertEqual(out["peak"], 0)
        self.assertEqual(out["crc32"], "%08x" % zlib.crc32(b""))

    def test_bad_magic(self):
        with self.assertRaises(GsmError):
            parse(b"NOTGSM!!" + bytes(16))

    def test_truncated_header(self):
        with self.assertRaises(GsmError):
            parse(b"GSM0610A" + b"\x00" * 4)

    def test_bad_rate(self):
        with self.assertRaises(GsmError):
            parse(pack(0, 33, 0, []))

    def test_bad_ms_mode(self):
        with self.assertRaises(GsmError):
            parse(pack(2, 33, 8000, []))

    def test_truncated_packet_table(self):
        # Header claims three packets but only one length word follows.
        data = b"GSM0610A" + struct.pack("<BBHI", 0, 33, 8000, 3)
        data += struct.pack("<I", 33) + bytes(33)
        with self.assertRaises(GsmError):
            parse(data)

    def test_packet_payload_truncated(self):
        data = b"GSM0610A" + struct.pack("<BBHI", 0, 33, 8000, 1)
        data += struct.pack("<I", 64) + bytes(20)
        with self.assertRaises(GsmError):
            parse(data)

    def test_invalid_std_block_align(self):
        with self.assertRaises(GsmError):
            parse(pack(0, 65, 8000, []))

    def test_invalid_ms_block_align(self):
        with self.assertRaises(GsmError):
            parse(pack(1, 42, 8000, []))
        with self.assertRaises(GsmError):
            parse(pack(1, 33, 8000, []))

    def test_ms_packet_length_outside_allocation_table(self):
        with self.assertRaises(GsmError):
            parse(pack(1, MS_DEFAULT_BLOCK, 8000, [bytes(42)]))
        with self.assertRaises(GsmError):
            parse(pack(1, MS_DEFAULT_BLOCK, 8000, [bytes(40)]))

    def test_std_packet_wrong_length(self):
        with self.assertRaises(GsmError):
            parse(pack(0, GSM_BLOCK_SIZE, 8000, [bytes(32)]))


class BitReaderTests(unittest.TestCase):
    def test_big_endian_msb_first(self):
        r = BitReader(b"\xd4\x35", lsb=False)
        self.assertEqual(r.read(6), 0b110101)  # top six bits of 0xd4
        self.assertEqual(r.read(2), 0b00)      # low two bits of 0xd4
        self.assertEqual(r.read(8), 0x35)

    def test_little_endian_lsb_first(self):
        r = BitReader(b"\x0a", lsb=True)
        # Low nibble bits 0..3 of 0x0a are 0,1,0,1 -> field value 0b1010.
        self.assertEqual(r.read(4), 0b1010)
        self.assertEqual(r.bit_pos, 4)

    def test_truncation_raises(self):
        r = BitReader(b"\xff", lsb=False)
        r.read(8)
        with self.assertRaises(GsmError):
            r.read(1)


class ApcModeTests(unittest.TestCase):
    def test_mode_mapping(self):
        self.assertEqual(ms_apcm_mode(65), 0)
        self.assertEqual(ms_apcm_mode(62), 1)
        self.assertEqual(ms_apcm_mode(41), 8)
        for n in range(MS_BLOCK_MIN, MS_BLOCK_MAX + 1, MS_BLOCK_STEP):
            mode = ms_apcm_mode(n)
            self.assertGreaterEqual(mode, 0)
            self.assertLessEqual(mode, 8)

    def test_mode_rejects_bad_length(self):
        for n in (33, 40, 42, 64, 66, 100):
            with self.assertRaises(GsmError):
                ms_apcm_mode(n)


class StandardModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = STD_FILE.read_bytes()
        cls.out = parse(cls.data)
        cls.ms_mode, cls.ba, cls.rate, cls.samples = decode_container(cls.data)
        _raw, cls.packets = read_packets(STD_FILE)

    def test_metadata(self):
        self.assertFalse(self.out["ms_mode"])
        self.assertIs(self.out["ms_mode"], False)
        self.assertEqual(self.out["block_align"], GSM_BLOCK_SIZE)
        self.assertEqual(self.ba, GSM_BLOCK_SIZE)
        self.assertEqual(self.rate, 8000)

    def test_two_frames_160_samples_each(self):
        # Two 33-byte standard packets -> 2 * 160 samples.
        self.assertEqual(len(self.packets), 2)
        self.assertTrue(all(len(p) == GSM_BLOCK_SIZE for p in self.packets))
        self.assertEqual(self.out["samples"], 320)
        self.assertEqual(len(self.samples), 320)

    def test_output_contract(self):
        assert_pcm_contract(self, self.samples)
        self.assertGreater(self.out["peak"], 0)
        self.assertEqual(self.out["peak"], max(abs(v) for v in self.samples))
        self.assertEqual(len(self.out["head"]), 8)
        self.assertEqual(len(self.out["tail"]), 4)
        self.assertEqual(self.out["head"], self.samples[:8])
        self.assertEqual(self.out["tail"], self.samples[-4:])

    def test_crc32_matches_pcm_bytes(self):
        raw = b"".join(struct.pack("<h", v) for v in self.samples)
        self.assertEqual("%08x" % zlib.crc32(raw), self.out["crc32"])
        self.assertEqual(self.out["crc32"], EXPECTED_STD_CRC)

    def test_deterministic(self):
        self.assertEqual(parse(self.data), self.out)

    def test_cross_packet_state_carries(self):
        # The container decodes both packets through one stateful decoder, so
        # the second frame must depend on the first frame's LAR / filter
        # memory and differ from a freshly initialised decode of packet 1.
        first, second = self.samples[:160], self.samples[160:]
        self.assertNotEqual(first, second)
        fresh_second = GsmDecoder().decode_frame(self.packets[1], lsb=False)
        self.assertNotEqual(second, fresh_second)

    def test_zero_frame_does_not_crash_and_quantises(self):
        samples = GsmDecoder().decode_frame(bytes(GSM_BLOCK_SIZE))
        self.assertEqual(len(samples), 160)
        assert_pcm_contract(self, samples)


class MsModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = MS_FILE.read_bytes()
        cls.out = parse(cls.data)
        cls.ms_mode, cls.ba, cls.rate, cls.samples = decode_container(cls.data)
        _raw, cls.packets = read_packets(MS_FILE)

    def test_metadata(self):
        self.assertTrue(self.out["ms_mode"])
        self.assertIs(self.out["ms_mode"], True)
        self.assertEqual(self.out["block_align"], MS_BLOCK_MAX)
        self.assertEqual(self.ba, MS_BLOCK_MAX)
        self.assertEqual(self.rate, 8000)
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(len(self.packets[0]), MS_BLOCK_MAX)

    def test_double_frame_320_samples(self):
        # One 65-byte little-endian block holds two 160-sample frames.
        self.assertEqual(self.out["samples"], 320)
        self.assertEqual(len(self.samples), 320)

    def test_output_contract(self):
        assert_pcm_contract(self, self.samples)
        self.assertGreater(self.out["peak"], 0)
        self.assertEqual(self.out["peak"], max(abs(v) for v in self.samples))
        self.assertEqual(self.out["head"], self.samples[:8])
        self.assertEqual(self.out["tail"], self.samples[-4:])

    def test_crc32_matches_pcm_bytes(self):
        raw = b"".join(struct.pack("<h", v) for v in self.samples)
        self.assertEqual("%08x" % zlib.crc32(raw), self.out["crc32"])
        self.assertEqual(self.out["crc32"], EXPECTED_MS_CRC)

    def test_deterministic(self):
        self.assertEqual(parse(self.data), self.out)

    def test_two_halves_share_state(self):
        first, second = self.samples[:160], self.samples[160:]
        self.assertNotEqual(first, second)


class MsBlockLengthMatrixTests(unittest.TestCase):
    """Every legal MS block length 41..65 step 3 maps to an APCM mode and
    decodes to a 320-sample double frame."""

    def test_all_lengths(self):
        for n in range(MS_BLOCK_MIN, MS_BLOCK_MAX + 1, MS_BLOCK_STEP):
            with self.subTest(block=n):
                packet = pattern_packet(n)
                data = pack(1, n, 8000, [packet])
                out = parse(data)
                ms_mode, ba, rate, samples = decode_container(data)
                self.assertTrue(ms_mode)
                self.assertEqual(ba, n)
                self.assertEqual(rate, 8000)
                self.assertEqual(out["block_align"], n)
                self.assertEqual(len(samples), 320)
                self.assertEqual(out["samples"], 320)
                assert_pcm_contract(self, samples)
                # Deterministic across independent containers.
                self.assertEqual(parse(data)["crc32"], out["crc32"])

    def test_default_block_align_zero_means_65(self):
        data = pack(1, 0, 8000, [pattern_packet(MS_BLOCK_MAX)])
        out = parse(data)
        self.assertTrue(out["ms_mode"])
        self.assertEqual(out["block_align"], MS_BLOCK_MAX)
        self.assertEqual(out["samples"], 320)

    def test_shipped_ms_pattern_matches_matrix_65(self):
        _data, packets = read_packets(MS_FILE)
        self.assertEqual(packets[0], pattern_packet(MS_BLOCK_MAX))


class GsminfoCliTests(unittest.TestCase):
    def test_cli_reports_both_samples(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "gsminfo.py"),
             str(STD_FILE), str(MS_FILE)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = json.loads(proc.stdout)
        self.assertEqual(len(rows), 2)
        by_file = {Path(row["file"]).name: row for row in rows}
        self.assertNotIn("error", by_file["voice_std.gsm"])
        self.assertNotIn("error", by_file["voice_ms.gsm"])
        std = by_file["voice_std.gsm"]
        ms = by_file["voice_ms.gsm"]
        self.assertFalse(std["ms_mode"])
        self.assertEqual(std["samples"], 320)
        self.assertEqual(std["crc32"], EXPECTED_STD_CRC)
        self.assertTrue(ms["ms_mode"])
        self.assertEqual(ms["samples"], 320)
        self.assertEqual(ms["crc32"], EXPECTED_MS_CRC)


if __name__ == "__main__":
    unittest.main()
