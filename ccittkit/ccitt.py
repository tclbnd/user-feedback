"""ITU-T T.4 (Group 3 1D/2D) and T.6 (Group 4 2D MMR) fax bilevel decoder.

The FAXC container layout is documented in ``README.md``.  The compressed
payload follows ITU-T T.4 for Group 3 (one-dimensional run codes and the
two-dimensional Modified READ mode codes) and ITU-T T.6 for Group 4 (MMR).

Internally every scan line is a raster of ``0`` (white) / ``1`` (black)
bytes.  As required by the standards every line starts with a white run
whose length may be zero (a ``W0``/``B0`` terminating code is used to switch
colour immediately).
"""

import bisect
import struct
import zlib

from .tables import BLACK_CODES, MODE_2D_CODES, WHITE_CODES

MAGIC = b"FAXC"

MODE_G3_1D = 1
MODE_G3_2D = 2
MODE_G4_2D = 3

MODE_NAMES = {
    MODE_G3_1D: "G3_1D",
    MODE_G3_2D: "G3_2D",
    MODE_G4_2D: "G4_2D",
}

# Header ``flags`` bits (see README.md).
FLAG_LSB_FIRST = 0x01
FLAG_WHITE_IS_ZERO = 0x02
FLAG_BYTE_ALIGNED_EOL = 0x04

# An EOL code is eleven zero bits followed by a one (12 bits total).
EOL_ZERO_BITS = 11
# RTC (Return To Control) is six consecutive EOL codes; T.6 EOFB is two.
RTC_EOL_COUNT = 6
EOFB_EOL_COUNT = 2
# A run-code symbol below this value is a terminating code (run lengths 0..63);
# symbols >= 64 are make-up codes (multiples of 64).
TERMINATOR_MAX = 63

# T.4 G3-2D per-line tag bit polarity (as specified by T.4 / implemented by
# libtiff): the single bit following an EOL is ``1`` for a one-dimensional
# line and ``0`` for a two-dimensional (MR) line.
G32_TAG_1D = 1
G32_TAG_2D = 0

# 2D Vertical mode code -> signed displacement of a1 relative to b1.
VERTICAL_OFFSET = {
    "VL3": -3,
    "VL2": -2,
    "VL1": -1,
    "V0": 0,
    "VR1": 1,
    "VR2": 2,
    "VR3": 3,
}


class CcittError(ValueError):
    """Raised when a FAXC container or its CCITT bitstream is invalid."""


def _build_trie(entries):
    """Build a binary prefix trie from ``(symbol, code_bits_msb, length)``."""
    root = {}
    for sym, bits, length in entries:
        node = root
        for shift in range(length - 1, -1, -1):
            b = (bits >> shift) & 1
            node = node.setdefault(b, {})
        node["sym"] = sym
    return root


_WHITE_TRIE = _build_trie(WHITE_CODES)
_BLACK_TRIE = _build_trie(BLACK_CODES)
_MODE_TRIE = _build_trie(MODE_2D_CODES)


class BitReader:
    """Read bits in transmission order from a byte string.

    Default (``lsb_first=False``) is the canonical CCITT packing where the
    most significant bit of each byte is transmitted first.  With
    ``lsb_first=True`` the least significant bit of each byte comes first;
    this is equivalent to bit-reversing every byte of an MSB-first stream.
    Huffman code strings are always interpreted in transmission order, so
    the same tries decode both packings.
    """

    def __init__(self, data: bytes, lsb_first: bool = False):
        self.data = bytes(data)
        self.lsb_first = bool(lsb_first)
        self.bitlen = len(self.data) * 8
        self.pos = 0

    def read_bit(self) -> int:
        if self.pos >= self.bitlen:
            raise CcittError("unexpected end of compressed bitstream")
        byte = self.data[self.pos >> 3]
        if self.lsb_first:
            bit = (byte >> (self.pos & 7)) & 1
        else:
            bit = (byte >> (7 - (self.pos & 7))) & 1
        self.pos += 1
        return bit

    def align_to_byte(self) -> None:
        """Advance to the next byte boundary (no-op when already aligned)."""
        rem = self.pos & 7
        if rem:
            self.pos += 8 - rem

    def snapshot(self) -> int:
        return self.pos

    def restore(self, pos: int) -> None:
        self.pos = pos

    def decode_trie(self, trie: dict):
        node = trie
        while "sym" not in node:
            b = self.read_bit()
            nxt = node.get(b)
            if nxt is None:
                raise CcittError(
                    "invalid CCITT Huffman codeword at bit position %d" % self.pos
                )
            node = nxt
        return node["sym"]


def _try_read_eol(br: BitReader) -> bool:
    """Consume one EOL marker if the stream currently starts with one.

    The marker is ``0``\ *11* ``1``.  Additional leading zero fill bits
    (used to byte-align EOL markers) are accepted, so a run of at least 11
    zeros terminated by a one matches.  On failure the reader position is
    restored and ``False`` is returned.
    """
    start = br.snapshot()
    zeros = 0
    while True:
        try:
            b = br.read_bit()
        except CcittError:
            br.restore(start)
            return False
        if b == 0:
            zeros += 1
            continue
        if zeros >= EOL_ZERO_BITS:
            return True
        br.restore(start)
        return False


def _count_eol_run(br: BitReader, limit: int = 8) -> int:
    """Count and consume a maximal run of consecutive EOL markers.

    A normal row introduction is a single EOL; RTC is six and T.6 EOFB is
    two back-to-back EOLs.  The returned count is the number of EOL markers
    consumed; the reader ends just after the last successful marker.
    """
    count = 0
    while count < limit and _try_read_eol(br):
        count += 1
    return count


def _decode_run_length(br: BitReader, trie: dict) -> int:
    """Decode one (possibly multi-segment make-up) run length.

    A run is a sequence of make-up codes (each contributing a multiple of
    64) followed by a terminating code (0..63).  Accumulating every symbol
    also covers streams that chain several make-up codes for very wide
    pages.
    """
    total = 0
    while True:
        sym = br.decode_trie(trie)
        total += sym
        if sym <= TERMINATOR_MAX:
            return total


def _decode_1d_row(br: BitReader, width: int) -> bytearray:
    """Decode one T.4 one-dimensional row into a ``0``/``1`` raster."""
    row = bytearray(width)
    x = 0
    color = 0  # 0 = white (first run of every line), 1 = black
    while x < width:
        trie = _WHITE_TRIE if color == 0 else _BLACK_TRIE
        length = _decode_run_length(br, trie)
        if x + length > width:
            raise CcittError(
                "CCITT run length %d exceeds row width %d at x=%d"
                % (length, width, x)
            )
        if color == 1 and length:
            row[x : x + length] = b"\x01" * length
        x += length
        color ^= 1
    return row


def _reference_changes(prev: bytearray, width: int):
    """Return the reference line's changing elements.

    Each entry is ``(position, new_colour)`` for a run boundary.  The list
    includes the line-head boundary at position 0 when the reference line
    starts black (its initial white run has length zero) and a virtual
    right sentinel at ``width``.  Entry colours alternate, which is what
    the MR/MMR geometry rules rely on.
    """
    changes = []
    if prev[0] == 1:
        changes.append((0, 1))
    for x in range(1, width):
        if prev[x] != prev[x - 1]:
            changes.append((x, prev[x]))
    changes.append((width, 1 - prev[-1]))
    return changes


def _find_b1_b2(changes, positions, width: int, a0: int, color: int):
    """Locate b1/b2 on the reference line for anchor ``a0`` and coding colour.

    ``b1`` is the first reference changing element at or to the right of
    ``a0`` whose colour is opposite to the current coding colour; ``b2`` is
    the following changing element (the right sentinel ``width`` is used
    when there is no further transition).
    """
    want = color ^ 1
    idx = bisect.bisect_left(positions, a0)
    while idx < len(changes) and changes[idx][1] != want:
        idx += 1
    if idx >= len(changes):
        return (width, want), (width, want)
    b1 = changes[idx]
    if idx + 1 < len(changes):
        b2 = changes[idx + 1]
    else:
        b2 = (width, want)
    return b1, b2


def _decode_2d_row(br: BitReader, width: int, prev: bytearray) -> bytearray:
    """Decode one T.4/T.6 two-dimensional (MR/MMR) row.

    Handles Pass, Horizontal (with two T.4 run lengths) and all seven
    Vertical displacements relative to the reference line, including the
    line-head and right-edge boundary conventions.
    """
    row = bytearray(width)
    changes = _reference_changes(prev, width)
    positions = [p for p, _ in changes]

    a0 = 0
    color = 0  # colour of the run currently being written at a0
    while a0 < width:
        mode = br.decode_trie(_MODE_TRIE)
        (b1_pos, _b1_color), (b2_pos, _b2_color) = _find_b1_b2(
            changes, positions, width, a0, color
        )

        if mode == "P":
            # Pass: skip the reference run pair by advancing the anchor to
            # b2.  The segment [a0, b2) keeps the current coding colour; the
            # colour state is NOT toggled (b2 is a geometric anchor that may
            # lie inside the coding line's current run), and the next mode
            # decides the actual coding-line transition.
            target = b2_pos
            if target < a0 or target > width:
                raise CcittError(
                    "Pass mode reaches invalid position %d (a0=%d)" % (target, a0)
                )
            if color == 1 and target > a0:
                row[a0:target] = b"\x01" * (target - a0)
            a0 = target

        elif mode == "H":
            # Horizontal: M(a0a1) then M(a1a2), each a T.4 run code.
            first_trie = _WHITE_TRIE if color == 0 else _BLACK_TRIE
            l1 = _decode_run_length(br, first_trie)
            color2 = color ^ 1
            second_trie = _WHITE_TRIE if color2 == 0 else _BLACK_TRIE
            l2 = _decode_run_length(br, second_trie)
            end = a0 + l1 + l2
            if end > width:
                raise CcittError(
                    "Horizontal runs (%d+%d) exceed row width %d at x=%d"
                    % (l1, l2, width, a0)
                )
            if color == 1 and l1:
                row[a0 : a0 + l1] = b"\x01" * l1
            a0 += l1
            color ^= 1
            if color == 1 and l2:
                row[a0 : a0 + l2] = b"\x01" * l2
            a0 += l2
            color ^= 1

        else:
            # Vertical mode: the coding transition a1 sits at b1 + offset.
            offset = VERTICAL_OFFSET[mode]
            a1 = b1_pos + offset
            if a1 < a0 or a1 > width:
                raise CcittError(
                    "Vertical mode %s places transition at %d outside "
                    "[%d, %d] (b1=%d)" % (mode, a1, a0, width, b1_pos)
                )
            if color == 1 and a1 > a0:
                row[a0:a1] = b"\x01" * (a1 - a0)
            a0 = a1
            color ^= 1

    return row


def decode_stream(payload: bytes, mode: int, flags: int, width: int, height: int):
    """Decode a FAXC payload into ``height`` (or fewer, on early terminator)
    raster rows.

    Returns ``(rows, terminated_early)`` where each row is a ``bytearray``
    of length ``width`` with ``1`` = black.  Missing rows after an RTC/EOFB
    are the caller's responsibility (they stay white in the output buffer).
    """
    br = BitReader(payload, lsb_first=bool(flags & FLAG_LSB_FIRST))
    rows = []
    # The virtual reference line before the first 2D line is all white.
    prev = bytearray(width)

    if mode == MODE_G4_2D:
        for _ in range(height):
            # T.6 has no per-line EOL; two consecutive EOLs are EOFB.
            if _count_eol_run(br) >= EOFB_EOL_COUNT:
                return rows, True
            row = _decode_2d_row(br, width, prev)
            rows.append(row)
            prev = row
        return rows, False

    # G3 (1D or mixed 1D/2D): every row is introduced by an EOL (which may
    # carry leading byte-alignment fill zeros).  A run of >= 2 EOLs at a
    # row boundary is the RTC sequence (normally six EOL codes).
    mixed_2d = mode == MODE_G3_2D
    for _ in range(height):
        eols = _count_eol_run(br)
        if eols >= EOFB_EOL_COUNT:
            return rows, True
        if eols == 0:
            raise CcittError(
                "missing EOL before scan line %d" % (len(rows) + 1)
            )

        if mixed_2d:
            tag = br.read_bit()
            if tag == G32_TAG_1D:
                row = _decode_1d_row(br, width)
            elif tag == G32_TAG_2D:
                row = _decode_2d_row(br, width, prev)
            else:  # pragma: no cover - read_bit only returns 0/1
                raise CcittError("invalid G3-2D line tag")
        else:
            row = _decode_1d_row(br, width)

        rows.append(row)
        prev = row

    return rows, False


def parse(data: bytes) -> dict:
    """Parse a complete ``FAXC`` container and return the JSON-summarised result."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
        raise CcittError("truncated FAXC header")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise CcittError("bad FAXC magic")

    width, height, mode, flags, _reserved, payload_len = struct.unpack_from(
        ">HHBBHI", data, 4
    )
    if mode not in MODE_NAMES:
        raise CcittError("unsupported FAXC mode %d" % mode)
    if width == 0 or height == 0:
        raise CcittError("FAXC dimensions must be non-zero")

    payload_end = 16 + payload_len
    if payload_end > len(data):
        raise CcittError("FAXC payload length %d exceeds file size %d"
                         % (payload_len, len(data) - 16))
    payload = data[16:payload_end]

    rows, _early = decode_stream(payload, mode, flags, width, height)

    if flags & FLAG_WHITE_IS_ZERO:
        white_value, black_value = 0, 255
    else:
        white_value, black_value = 255, 0

    picture = bytearray([white_value]) * (width * height)
    for y, row in enumerate(rows):
        base = y * width
        for x, is_black in enumerate(row):
            if is_black:
                picture[base + x] = black_value

    return {
        "width": width,
        "height": height,
        "mode": MODE_NAMES[mode],
        "rows_decoded": len(rows),
        "pixels": width * height,
        "first_row": list(picture[: min(width, 16)]),
        "picture_crc32": f"{zlib.crc32(picture) & 0xFFFFFFFF:08x}",
    }
