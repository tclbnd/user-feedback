"""Tests for the ITU-T T.4/T.6 CCITT decoder in ccittkit.ccitt.

The helpers below build small FAXC containers with a standards-shaped
encoder (Huffman run codes with make-up accumulation, T.4 G3-2D tag bits
and MR/MMR mode programs).  Expected CRCs are computed straight from the
known target rasters, so the tests do not rely on the decoder under test.
"""
import bisect
import pathlib
import struct
import unittest
import zlib

from ccittkit.ccitt import (
    CcittError,
    FLAG_BYTE_ALIGNED_EOL,
    FLAG_LSB_FIRST,
    FLAG_WHITE_IS_ZERO,
    MODE_G3_1D,
    MODE_G3_2D,
    MODE_G4_2D,
    parse,
)
from ccittkit.tables import BLACK_CODES, MODE_2D_CODES, WHITE_CODES

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"

EOL_BITS = "0" * 11 + "1"  # 12-bit EOL


# ---------------------------------------------------------------------------
# Test-side encoder / container helpers
# ---------------------------------------------------------------------------

def _code_map(entries):
    return {sym: format(bits, "0%db" % length) for sym, bits, length in entries}


WHITE_CODE = _code_map(WHITE_CODES)
BLACK_CODE = _code_map(BLACK_CODES)
MODE_CODE = _code_map(MODE_2D_CODES)

WHITE_MAKEUPS = sorted(s for s in WHITE_CODE if s >= 64)
BLACK_MAKEUPS = sorted(s for s in BLACK_CODE if s >= 64)

VERTICAL_NAME = {
    -3: "VL3", -2: "VL2", -1: "VL1", 0: "V0", 1: "VR1", 2: "VR2", 3: "VR3",
}


class BitPacker:
    """Collect transmission-order bits and pack them MSB- or LSB-first."""

    def __init__(self):
        self.bits = []

    def write(self, bit_string):
        self.bits.extend(1 if c == "1" else 0 for c in bit_string)

    def write_bit(self, bit):
        self.bits.append(int(bit))

    def align_byte(self):
        while len(self.bits) & 7:
            self.bits.append(0)

    def bytes_msb(self):
        bits = list(self.bits)
        bits += [0] * ((-len(bits)) & 7)
        out = bytearray()
        for i in range(0, len(bits), 8):
            value = 0
            for bit in bits[i:i + 8]:
                value = (value << 1) | bit
            out.append(value)
        return bytes(out)

    def bytes_lsb(self):
        """Pack transmission bit k into bit (k mod 8) of byte k // 8."""
        bits = list(self.bits)
        bits += [0] * ((-len(bits)) & 7)
        out = bytearray()
        for i in range(0, len(bits), 8):
            value = 0
            for j, bit in enumerate(bits[i:i + 8]):
                value |= bit << j
            out.append(value)
        return bytes(out)


def encode_run(color, length):
    """Encode a run length with make-up segment(s) plus a terminator."""
    code = WHITE_CODE if color == 0 else BLACK_CODE
    makeups = WHITE_MAKEUPS if color == 0 else BLACK_MAKEUPS
    out = ""
    while length > 63:
        makeup = max(m for m in makeups if m <= length)
        out += code[makeup]
        length -= makeup
    return out + code[length]


def runs_of(row):
    """Return ``(colour, length)`` runs starting with white (colour 0)."""
    runs = []
    length = 0
    color = 0
    for pixel in row:
        if pixel == color:
            length += 1
        else:
            runs.append((color, length))
            color = pixel
            length = 1
    runs.append((color, length))
    return runs


def encode_1d_row(row):
    return "".join(encode_run(color, length) for color, length in runs_of(row))


def reference_changes(prev, width):
    changes = []
    if prev[0] == 1:
        changes.append((0, 1))
    for x in range(1, width):
        if prev[x] != prev[x - 1]:
            changes.append((x, prev[x]))
    changes.append((width, 1 - prev[-1]))
    return changes


def encode_2d_row(packer, row, prev, width):
    """Append a valid MR/MMR program for ``row`` against reference ``prev``.

    Uses an exact Vertical mode whenever the coding transition coincides with
    ``b1 + d`` for one of the seven displacements; otherwise two Horizontal
    runs (which can represent any line, including a zero-length white run at
    the left edge).
    """
    changes = reference_changes(prev, width)
    positions = [p for p, _ in changes]
    a0 = 0
    color = 0
    while a0 < width:
        want = color ^ 1
        idx = bisect.bisect_left(positions, a0)
        while idx < len(changes) and changes[idx][1] != want:
            idx += 1
        b1_pos = changes[idx][0] if idx < len(changes) else width

        run_end = a0
        while run_end < width and row[run_end] == color:
            run_end += 1
        displacement = run_end - b1_pos

        if run_end > a0 and run_end < width and displacement in VERTICAL_NAME:
            packer.write(MODE_CODE[VERTICAL_NAME[displacement]])
            a0 = run_end
            color ^= 1
            continue

        first_len = run_end - a0
        second_end = run_end
        while second_end < width and row[second_end] == (color ^ 1):
            second_end += 1
        second_len = second_end - run_end

        packer.write(MODE_CODE["H"])
        packer.write(encode_run(color, first_len))
        packer.write(encode_run(color ^ 1, second_len))
        a0 = second_end
        # Horizontal restores the current colour after two runs.


def build_faxc(width, height, mode, payload, flags=0):
    header = struct.pack(
        ">4sHHBBHI", b"FAXC", width, height, mode, flags, 0, len(payload)
    )
    return header + payload


def grayscale_crc(rows, width, height, white_is_zero=False):
    """CRC-32 of the 8-bit grayscale buffer the decoder should produce."""
    white_value = 0 if white_is_zero else 255
    black_value = 255 if white_is_zero else 0
    picture = bytearray([white_value]) * (width * height)
    for y, row in enumerate(rows[:height]):
        for x, black in enumerate(row[:width]):
            if black:
                picture[y * width + x] = black_value
    return f"{zlib.crc32(picture) & 0xFFFFFFFF:08x}"


def make_row(width, black_ranges):
    row = [0] * width
    for start, end in black_ranges:
        for x in range(start, min(end, width)):
            row[x] = 1
    return row


# ---------------------------------------------------------------------------
# Provided example files
# ---------------------------------------------------------------------------

class ExampleFileTests(unittest.TestCase):
    def test_g3_basic(self):
        result = parse((EX / "g3_1d.faxc").read_bytes())
        self.assertEqual(result["mode"], "G3_1D")
        self.assertEqual(result["width"], 32)
        self.assertEqual(result["height"], 4)
        self.assertEqual(result["rows_decoded"], 4)
        self.assertEqual(result["pixels"], 128)
        # Independently decoded by libtiff fax2tiff/tiffcp as well.
        self.assertEqual(result["picture_crc32"], "c073be19")
        self.assertEqual(
            result["first_row"], [255] * 8 + [0] * 8
        )

    def test_g4_mmr_example(self):
        result = parse((EX / "g4_mmr.faxc").read_bytes())
        self.assertEqual(result["mode"], "G4_2D")
        self.assertEqual(result["width"], 48)
        self.assertEqual(result["height"], 10)
        self.assertEqual(result["rows_decoded"], 10)
        self.assertEqual(result["pixels"], 480)
        # Matches a independent libtiff Group-4 decode of the raw payload.
        self.assertEqual(result["picture_crc32"], "edea71ca")
        self.assertEqual(
            result["first_row"], [0] * 10 + [255] * 6
        )

    def test_bad_magic(self):
        with self.assertRaises(CcittError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_truncated_header(self):
        with self.assertRaises(CcittError):
            parse(b"FAX")

    def test_unknown_mode(self):
        data = build_faxc(8, 1, 9, b"\x00")
        with self.assertRaises(CcittError):
            parse(data)

    def test_payload_beyond_file(self):
        header = struct.pack(">4sHHBBHI", b"FAXC", 8, 1, MODE_G3_1D, 0, 0, 99)
        with self.assertRaises(CcittError):
            parse(header + b"\x00\x00")

    def test_garbage_bitstream(self):
        # All-one bits cannot start with an EOL and contain no valid frame.
        payload = b"\xff" * 8
        with self.assertRaises(CcittError):
            parse(build_faxc(8, 1, MODE_G3_1D, payload))


# ---------------------------------------------------------------------------
# G3 1D: make-up accumulation, flags, EOL/RTC framing
# ---------------------------------------------------------------------------

class G3OneDimensionalTests(unittest.TestCase):
    def _g3_payload(self, rows, width, aligned_eol=False, packer=None):
        packer = packer or BitPacker()
        for row in rows:
            if aligned_eol:
                packer.align_byte()  # leading zero fill -> EOL on a byte boundary
            packer.write(EOL_BITS)
            packer.write(encode_1d_row(row))
        return packer

    def test_simple_rows_exact_crc(self):
        width = 16
        rows = [
            make_row(width, [(4, 8), (12, 16)]),
            make_row(width, [(0, 5)]),
            [0] * width,
            [1] * width,
        ]
        packer = self._g3_payload(rows, width)
        data = build_faxc(width, len(rows), MODE_G3_1D, packer.bytes_msb())
        result = parse(data)
        self.assertEqual(result["rows_decoded"], 4)
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, len(rows))
        )

    def test_multi_segment_makeup_and_super_wide(self):
        # A 5000-pixel all-black row needs M2560 + M2368 + M64 + terminator.
        width = 5000
        rows = [[1] * width]
        packer = self._g3_payload(rows, width)
        payload = packer.bytes_msb()
        self.assertGreater(len(payload), 0)
        result = parse(build_faxc(width, 1, MODE_G3_1D, payload))
        self.assertEqual(result["rows_decoded"], 1)
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, 1)
        )
        self.assertEqual(result["first_row"], [0] * 16)  # black -> 0

    def test_single_makeup_plus_terminator(self):
        width = 128
        # 128 black: W0 then black make-up 128 + black terminator 0.
        rows = [[1] * width]
        result = parse(
            build_faxc(width, 1, MODE_G3_1D, self._g3_payload(rows, width).bytes_msb())
        )
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, 1)
        )

    def test_lsb_first_flag(self):
        width = 24
        rows = [
            make_row(width, [(0, 10)]),
            make_row(width, [(6, 18), (20, 24)]),
            [0] * width,
        ]
        packer = self._g3_payload(rows, width)
        msb_payload = packer.bytes_msb()
        lsb_payload = packer.bytes_lsb()
        # The two packings must be byte-different but decode identically.
        self.assertNotEqual(msb_payload, lsb_payload)

        msb_result = parse(
            build_faxc(width, len(rows), MODE_G3_1D, msb_payload, flags=0)
        )
        lsb_result = parse(
            build_faxc(
                width, len(rows), MODE_G3_1D, lsb_payload,
                flags=FLAG_LSB_FIRST,
            )
        )
        expected_crc = grayscale_crc(rows, width, len(rows))
        self.assertEqual(msb_result["picture_crc32"], expected_crc)
        self.assertEqual(lsb_result["picture_crc32"], expected_crc)
        self.assertEqual(lsb_result["first_row"], msb_result["first_row"])

    def test_white_is_zero_inverts_output(self):
        width = 8
        rows = [make_row(width, [(2, 5)])]  # WWBBBWWW
        payload = self._g3_payload(rows, width).bytes_msb()

        normal = parse(build_faxc(width, 1, MODE_G3_1D, payload, flags=0))
        inverted = parse(
            build_faxc(
                width, 1, MODE_G3_1D, payload, flags=FLAG_WHITE_IS_ZERO
            )
        )
        self.assertEqual(
            normal["picture_crc32"], grayscale_crc(rows, width, 1, False)
        )
        self.assertEqual(
            inverted["picture_crc32"], grayscale_crc(rows, width, 1, True)
        )
        # Row starts white: normal first pixel 255, white_is_zero -> 0.
        self.assertEqual(normal["first_row"][0], 255)
        self.assertEqual(inverted["first_row"][0], 0)
        # Black run (x=2..4): normal 0, inverted 255.
        self.assertEqual(normal["first_row"][2], 0)
        self.assertEqual(inverted["first_row"][2], 255)

    def test_byte_aligned_eol_with_leading_fill_zeros(self):
        width = 32
        rows = [
            make_row(width, [(0, 8), (16, 24)]),
            make_row(width, [(4, 28)]),
            [1] * width,
        ]
        packer = BitPacker()
        for row in rows:
            packer.align_byte()          # pad with leading zero fill
            packer.write(EOL_BITS)       # EOL now starts on a byte boundary
            packer.write(encode_1d_row(row))
        payload = packer.bytes_msb()
        result = parse(
            build_faxc(
                width, len(rows), MODE_G3_1D, payload,
                flags=FLAG_BYTE_ALIGNED_EOL,
            )
        )
        self.assertEqual(result["rows_decoded"], 3)
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, len(rows))
        )

    def test_extra_leading_zeros_accepted_without_flag(self):
        # EOL for row 1 gets three extra fill zeros (not byte alignment).
        width = 8
        p = BitPacker()
        row0 = [0] * width
        row1 = [1] * width
        p.write(EOL_BITS)
        p.write(encode_1d_row(row0))
        p.write("000")            # extra leading fill before the next EOL
        p.write(EOL_BITS)
        p.write(encode_1d_row(row1))
        result = parse(build_faxc(width, 2, MODE_G3_1D, p.bytes_msb()))
        self.assertEqual(
            result["picture_crc32"], grayscale_crc([row0, row1], width, 2)
        )

    def test_rtc_early_termination_pads_white_rows(self):
        width = 16
        decoded_rows = [
            make_row(width, [(0, 6)]),
            make_row(width, [(8, 14)]),
        ]
        height = 4  # two rows missing after RTC -> padded white
        p = BitPacker()
        for row in decoded_rows:
            p.write(EOL_BITS)
            p.write(encode_1d_row(row))
        p.write(EOL_BITS * 6)  # RTC
        payload = p.bytes_msb()

        result = parse(build_faxc(width, height, MODE_G3_1D, payload))
        self.assertEqual(result["rows_decoded"], 2)
        expected_full = decoded_rows + [[0] * width, [0] * width]
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(expected_full, width, height)
        )

    def test_rtc_with_byte_aligned_fill(self):
        width = 8
        decoded_rows = [[1] * width]
        height = 3
        p = BitPacker()
        p.align_byte()
        p.write(EOL_BITS)
        p.write(encode_1d_row(decoded_rows[0]))
        p.align_byte()  # fill before RTC so the RTC run starts byte aligned
        p.write(EOL_BITS * 6)
        result = parse(
            build_faxc(
                width, height, MODE_G3_1D, p.bytes_msb(),
                flags=FLAG_BYTE_ALIGNED_EOL,
            )
        )
        self.assertEqual(result["rows_decoded"], 1)
        expected = decoded_rows + [[0] * width, [0] * width]
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(expected, width, height)
        )


# ---------------------------------------------------------------------------
# G3 2D mixed 1D/2D rows (T.4 tag: 1 = 1D line, 0 = 2D MR line)
# ---------------------------------------------------------------------------

class G3TwoDimensionalTests(unittest.TestCase):
    def _mixed_payload(self, width, rows, tags):
        """Build a G3-2D payload; ``tags[i]`` is the per-line tag bit."""
        p = BitPacker()
        prev = [0] * width
        for row, tag in zip(rows, tags):
            p.write(EOL_BITS)
            p.write_bit(tag)
            if tag == 1:
                p.write(encode_1d_row(row))
            else:
                encode_2d_row(p, row, prev, width)
            prev = list(row)
        return p.bytes_msb()

    def test_tag_polarity_mixed_rows(self):
        width = 16
        row_1d = make_row(width, [(4, 8), (12, 16)])   # ....####....####
        row_2d = make_row(width, [(0, 6)])             # ######..........
        # Standard T.4 / libtiff convention: tag 1 -> 1D, tag 0 -> 2D.
        payload = self._mixed_payload(width, [row_1d, row_2d], tags=[1, 0])
        result = parse(build_faxc(width, 2, MODE_G3_2D, payload))
        self.assertEqual(result["mode"], "G3_2D")
        self.assertEqual(result["rows_decoded"], 2)
        self.assertEqual(
            result["picture_crc32"],
            grayscale_crc([row_1d, row_2d], width, 2),
        )
        self.assertEqual(
            result["first_row"], [255] * 4 + [0] * 4 + [255] * 4 + [0] * 4
        )

    def test_many_mixed_rows_roundtrip(self):
        width = 48
        # Deterministic structured / pseudo-random rows that exercise the
        # MR geometry against their predecessors.
        rows = [
            make_row(width, [(10, 20)]),
            make_row(width, [(2, 12)]),
            make_row(width, [(2, 12), (30, 42)]),
            [0] * width,
            [1] * width,
            make_row(width, [(x, x + 1) for x in range(0, width, 3)]),
            make_row(width, [(x, x + 2) for x in range(2, width, 5)]),
            make_row(width, [(0, 1), (width - 2, width)]),
        ]
        tags = [0, 0, 1, 0, 1, 0, 0, 1]  # deliberately mixed
        payload = self._mixed_payload(width, rows, tags)
        result = parse(build_faxc(width, len(rows), MODE_G3_2D, payload))
        self.assertEqual(result["rows_decoded"], len(rows))
        self.assertEqual(
            result["picture_crc32"],
            grayscale_crc(rows, width, len(rows)),
        )

    def test_g3_2d_rtc_early_termination(self):
        width = 12
        rows = [make_row(width, [(3, 9)])]
        height = 3
        p = BitPacker()
        p.write(EOL_BITS)
        p.write_bit(0)  # 2D line
        encode_2d_row(p, rows[0], [0] * width, width)
        p.write(EOL_BITS * 6)  # RTC
        result = parse(build_faxc(width, height, MODE_G3_2D, p.bytes_msb()))
        self.assertEqual(result["rows_decoded"], 1)
        expected = rows + [[0] * width, [0] * width]
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(expected, width, height)
        )


# ---------------------------------------------------------------------------
# G4 MMR 2D
# ---------------------------------------------------------------------------

class G4MmrTests(unittest.TestCase):
    def _g4_payload(self, width, rows, eofb=False):
        p = BitPacker()
        prev = [0] * width
        for row in rows:
            encode_2d_row(p, row, prev, width)
            prev = list(row)
        if eofb:
            p.write(EOL_BITS * 2)
        return p.bytes_msb()

    def test_mmr_bars_roundtrip(self):
        width = 48
        rows = [
            make_row(width, [(10, 20)]),
            make_row(width, [(2, 12)]),
            make_row(width, [(4, 14)]),
            make_row(width, [(6, 16)]),
            make_row(width, [(8, 18), (28, 40)]),
            make_row(width, [(10, 20), (30, 41)]),
            make_row(width, [(12, 22), (32, 42)]),
            make_row(width, [(14, 24), (34, 43)]),
            make_row(width, [(16, 26), (36, 42)]),
            make_row(width, [(18, 28), (38, 45)]),
        ]
        payload = self._g4_payload(width, rows, eofb=True)
        # height exactly equals decoded rows: EOFB trailing is harmless.
        result = parse(build_faxc(width, len(rows), MODE_G4_2D, payload))
        self.assertEqual(result["mode"], "G4_2D")
        self.assertEqual(result["rows_decoded"], 10)
        self.assertEqual(
            result["picture_crc32"],
            grayscale_crc(rows, width, len(rows)),
        )

    def test_mmr_eofb_early_termination_pads_white(self):
        width = 16
        rows = [
            make_row(width, [(0, 4)]),
            make_row(width, [(12, 16)]),
        ]
        height = 5
        payload = self._g4_payload(width, rows, eofb=True)
        result = parse(build_faxc(width, height, MODE_G4_2D, payload))
        self.assertEqual(result["rows_decoded"], 2)
        expected = rows + [[0] * width for _ in range(height - len(rows))]
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(expected, width, height)
        )

    def test_mmr_without_eofb_exact_height(self):
        width = 8
        rows = [[1] * width, [0] * width, make_row(width, [(1, 7)])]
        payload = self._g4_payload(width, rows, eofb=False)
        result = parse(build_faxc(width, 3, MODE_G4_2D, payload))
        self.assertEqual(result["rows_decoded"], 3)
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, 3)
        )

    def test_mmr_lsb_first(self):
        width = 20
        rows = [
            make_row(width, [(0, 8)]),
            make_row(width, [(6, 14), (16, 20)]),
        ]
        p = BitPacker()
        prev = [0] * width
        for row in rows:
            encode_2d_row(p, row, prev, width)
            prev = list(row)
        payload = p.bytes_lsb()
        result = parse(
            build_faxc(
                width, len(rows), MODE_G4_2D, payload, flags=FLAG_LSB_FIRST
            )
        )
        self.assertEqual(
            result["picture_crc32"], grayscale_crc(rows, width, len(rows))
        )

    def test_lsb_first_is_per_byte_bit_reversal_of_example(self):
        # The shipped G4 example is MSB-packed.  Reversing the bits of every
        # payload byte yields the LSB-first packing; the flag must decode the
        # identical image (CRC edea71ca, independently libtiff-verified).
        raw = (EX / "g4_mmr.faxc").read_bytes()
        payload = raw[16:16 + struct.unpack_from(">I", raw, 12)[0]]
        reversed_payload = bytes(int(f"{b:08b}"[::-1], 2) for b in payload)
        data = build_faxc(48, 10, MODE_G4_2D, reversed_payload,
                          flags=FLAG_LSB_FIRST)
        result = parse(data)
        self.assertEqual(result["rows_decoded"], 10)
        self.assertEqual(result["picture_crc32"], "edea71ca")


# ---------------------------------------------------------------------------
# Explicit MR mode programs: Pass and all seven Vertical displacements
# ---------------------------------------------------------------------------

class ModeProgramTests(unittest.TestCase):
    def _decode_program(self, width, prev, bit_string):
        from ccittkit.ccitt import BitReader, _decode_2d_row

        payload = BitPacker()
        payload.write(bit_string)
        data = payload.bytes_msb()
        return _decode_2d_row(BitReader(data), width, bytearray(prev))

    def _finish_black_to_edge(self, width, boundary):
        """Horizontal program that paints [boundary, width) black."""
        return (
            MODE_CODE["H"]
            + encode_run(1, width - boundary)  # black remainder
            + encode_run(0, 0)                 # zero white run
        )

    def test_seven_vertical_offsets(self):
        width = 20
        b1 = 10  # reference has a black run starting at b1
        prev = make_row(width, [(b1, width)])
        expected_offset = {
            "VL3": -3, "VL2": -2, "VL1": -1, "V0": 0,
            "VR1": 1, "VR2": 2, "VR3": 3,
        }
        for name, delta in expected_offset.items():
            boundary = b1 + delta
            # One Vertical sets the first boundary; Horizontal finishes the
            # row with a black run to the right edge.
            program = MODE_CODE[name] + self._finish_black_to_edge(width, boundary)
            row = self._decode_program(width, prev, program)
            expected = [0] * boundary + [1] * (width - boundary)
            self.assertEqual(list(row), expected, msg=name)

    def test_pass_mode(self):
        width = 20
        # Reference runs: W4 | B6 [4,10) | W10 [10,20).
        prev = make_row(width, [(4, 10)])
        # At a0=0, colour=white: b1=(4,black), b2=(10,white).  Pass moves
        # the anchor to b2=10 while keeping the white colour; the following
        # Horizontal uses a zero white run and a 10-pixel black run.  This
        # exact program was also decoded identically by libtiff.
        program = (
            MODE_CODE["P"]
            + MODE_CODE["H"]
            + encode_run(0, 0)
            + encode_run(1, 10)
        )
        row = self._decode_program(width, prev, program)
        expected = [0] * 10 + [1] * 10
        self.assertEqual(list(row), expected)

    def test_horizontal_with_makeup_runs(self):
        width = 200
        prev = [0] * width
        # H with a long white run (make-up) and a long black run.
        program = MODE_CODE["H"]
        program += encode_run(0, 128)
        program += encode_run(1, 72)
        row = self._decode_program(width, prev, program)
        expected = [0] * 128 + [1] * 72
        self.assertEqual(list(row), expected)

    def test_line_head_reference_boundary(self):
        # Reference line starts black (zero-length leading white run): the
        # head changing element at position 0 is b1 for a white anchor.
        width = 12
        prev = [1] * width  # all-black reference -> head change at 0
        # VR2: a1 = b1(0) + 2 = 2 -> two leading white pixels, then the
        # finishing Horizontal paints the rest black.
        program = MODE_CODE["VR2"] + self._finish_black_to_edge(width, 2)
        row = self._decode_program(width, prev, program)
        self.assertEqual(list(row), [0, 0] + [1] * (width - 2))

    def test_vertical_out_of_range_raises(self):
        width = 8
        prev = make_row(width, [(7, 8)])  # b1=7 black
        # VR3 -> a1 = 10 > width -> CcittError
        program = MODE_CODE["VR3"] + MODE_CODE["H"] + encode_run(1, 0) + encode_run(0, 0)
        with self.assertRaises(CcittError):
            self._decode_program(width, prev, program)


if __name__ == "__main__":
    unittest.main()
