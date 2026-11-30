"""ITU-T T.4 (Group 3 1D/2D) and T.6 (Group 4 2D MMR) fax bilevel image decoder."""
import struct
import zlib
from .tables import BLACK_CODES, MODE_2D_CODES, WHITE_CODES

MAGIC = b"FAXC"
MODE_G3_1D = 1
MODE_G3_2D = 2
MODE_G4_2D = 3


class CcittError(ValueError):
    pass


def _build_trie(entries):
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


class _BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.bitlen = len(data) * 8
        self.pos = 0

    def read_bit(self) -> int:
        if self.pos >= self.bitlen:
            raise CcittError("unexpected end of bitstream")
        b = (self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1
        self.pos += 1
        return b

    def decode_trie(self, trie):
        node = trie
        while "sym" not in node:
            b = self.read_bit()
            if b not in node:
                raise CcittError("invalid CCITT Huffman codeword")
            node = node[b]
        return node["sym"]


def _decode_1d_basic(br: _BitReader, width: int) -> list:
    row = [0] * width
    x = 0
    color = 0
    while x < width:
        trie = _WHITE_TRIE if color == 0 else _BLACK_TRIE
        sym = br.decode_trie(trie)
        if x + sym > width:
            raise CcittError("run exceeds width")
        if color == 1:
            row[x : x + sym] = [1] * sym
        x += sym
        color ^= 1
    return row


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
        raise CcittError("truncated FAXC header")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise CcittError("bad FAXC magic")
    width, height, mode, flags, reserved, payload_len = struct.unpack_from(">HHBBHI", data, 4)
    if mode != MODE_G3_1D:
        raise CcittError("only basic G3 1D is currently supported")
    payload = data[16 : 16 + payload_len]
    br = _BitReader(payload)
    rows = []
    for _ in range(height):
        # Skip fixed 12-bit EOL
        eol = 0
        for _ in range(12):
            eol = (eol << 1) | br.read_bit()
        if eol != 1:
            raise CcittError("expected 12-bit EOL")
        rows.append(_decode_1d_basic(br, width))
    out = bytearray(width * height)
    off = 0
    for row in rows:
        for px in row:
            out[off] = 0 if px else 255
            off += 1
    return {
        "width": width,
        "height": height,
        "mode": "G3_1D",
        "rows_decoded": len(rows),
        "pixels": width * height,
        "first_row": list(out[: min(width, 16)]),
        "picture_crc32": f"{zlib.crc32(out) & 0xFFFFFFFF:08x}",
    }
