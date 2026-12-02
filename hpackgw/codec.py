"""RFC 7541 (HPACK) header block decoder and dynamic table gateway.

Standard library only. Provides the complete 61-entry static table,
RFC 7541 prefix integers (with multi-byte continuation and overflow
guards), literal strings with the static Huffman table and padding/EOS
validation, all four header field representations (indexed, literal with
incremental indexing, literal without indexing, never-indexed), the
32-byte-entry-overhead dynamic table with FIFO eviction, and frame-start
dynamic table size updates with upper-bound checks.
"""

from .huffman_table import HUFFMAN_CODES, HUFFMAN_LENGTHS

# RFC 7541 Appendix A static table (index 1..61).
STATIC_TABLE = (
    (":authority", ""),            # 1
    (":method", "GET"),            # 2
    (":method", "POST"),           # 3
    (":path", "/"),                # 4
    (":path", "/index.html"),      # 5
    (":scheme", "http"),           # 6
    (":scheme", "https"),          # 7
    (":status", "200"),            # 8
    (":status", "204"),            # 9
    (":status", "206"),            # 10
    (":status", "304"),            # 11
    (":status", "400"),            # 12
    (":status", "404"),            # 13
    (":status", "500"),            # 14
    ("accept-charset", ""),        # 15
    ("accept-encoding", "gzip, deflate"),  # 16
    ("accept-language", ""),        # 17
    ("accept-ranges", ""),         # 18
    ("accept", ""),                # 19
    ("access-control-allow-origin", ""),   # 20
    ("age", ""),                   # 21
    ("allow", ""),                 # 22
    ("authorization", ""),         # 23
    ("cache-control", ""),        # 24
    ("content-disposition", ""),   # 25
    ("content-encoding", ""),      # 26
    ("content-language", ""),       # 27
    ("content-length", ""),        # 28
    ("content-location", ""),      # 29
    ("content-range", ""),         # 30
    ("content-type", ""),          # 31
    ("cookie", ""),                # 32
    ("date", ""),                  # 33
    ("etag", ""),                  # 34
    ("expect", ""),                # 35
    ("expires", ""),                # 36
    ("from", ""),                  # 37
    ("host", ""),                  # 38
    ("if-match", ""),              # 39
    ("if-modified-since", ""),     # 40
    ("if-none-match", ""),         # 41
    ("if-range", ""),              # 42
    ("if-unmodified-since", ""),   # 43
    ("last-modified", ""),         # 44
    ("link", ""),                  # 45
    ("location", ""),              # 46
    ("max-forwards", ""),          # 47
    ("proxy-authenticate", ""),    # 48
    ("proxy-authorization", ""),   # 49
    ("range", ""),                 # 50
    ("referer", ""),                # 51
    ("refresh", ""),                # 52
    ("retry-after", ""),            # 53
    ("server", ""),                # 54
    ("set-cookie", ""),             # 55
    ("strict-transport-security", ""),     # 56
    ("transfer-encoding", ""),      # 57
    ("user-agent", ""),             # 58
    ("vary", ""),                   # 59
    ("via", ""),                    # 60
    ("www-authenticate", ""),      # 61
)

ENTRY_OVERHEAD = 32
# A continuation chain longer than this cannot represent any realistic
# HPACK index/size; reject it as an integer overflow instead of looping.
_MAX_CONTINUATION_SHIFT = 63


class HpackError(ValueError):
    """Raised when a header block violates RFC 7541."""


def decode_int(buf, pos, prefix_bits):
    """Decode an RFC 7541 5.1 prefix integer.

    Returns ``(value, new_pos)``.  The prefix occupies the low
    ``prefix_bits`` of the first byte; when it is all ones the value is
    followed by base-128 continuation bytes.
    """
    if pos >= len(buf):
        raise HpackError("unexpected end of buffer while reading integer")
    mask = (1 << prefix_bits) - 1
    value = buf[pos] & mask
    pos += 1
    if value < mask:
        return value, pos
    shift = 0
    while True:
        if pos >= len(buf):
            raise HpackError("truncated multi-byte prefix integer")
        octet = buf[pos]
        pos += 1
        value += (octet & 0x7F) << shift
        if not (octet & 0x80):
            return value, pos
        shift += 7
        if shift > _MAX_CONTINUATION_SHIFT:
            raise HpackError("HPACK prefix integer overflow")


class HuffmanDecoder:
    """Static RFC 7541 Huffman decoder backed by a binary trie."""

    __slots__ = ("root",)

    def __init__(self):
        root = [None, None, None]  # children 0/1, leaf symbol at index 2
        for symbol, (code, length) in enumerate(
                zip(HUFFMAN_CODES, HUFFMAN_LENGTHS)):
            node = root
            for bit_index in range(length - 1, -1, -1):
                bit = (code >> bit_index) & 1
                nxt = node[bit]
                if nxt is None:
                    nxt = [None, None, None]
                    node[bit] = nxt
                node = nxt
            if node[2] is not None:
                raise HpackError(f"duplicate Huffman code for symbol {symbol}")
            node[2] = symbol
        self.root = root

    def decode(self, data):
        root = self.root
        node = root
        out = bytearray()
        trailing = []  # bits walked since the last completed symbol
        for octet in data:
            for shift in range(7, -1, -1):
                bit = (octet >> shift) & 1
                nxt = node[bit]
                if nxt is None:
                    raise HpackError("invalid Huffman code sequence")
                node = nxt
                symbol = node[2]
                if symbol is not None:
                    if symbol == 256:  # EOS
                        raise HpackError(
                            "Huffman string contains the EOS symbol")
                    out.append(symbol)
                    node = root
                    trailing = []
                else:
                    trailing.append(bit)
        if node is not root:
            # Bits left after the final symbol are padding.  RFC 7541 5.2
            # requires padding to be the EOS prefix (all one bits) and to
            # span at most the remaining bits of the final octet (<= 7).
            if len(trailing) > 7 or any(bit != 1 for bit in trailing):
                raise HpackError("invalid Huffman padding")
        return bytes(out)


HUFFMAN_DECODER = HuffmanDecoder()


def decode_string(buf, pos):
    """Decode one HPACK string literal at ``pos``.

    Returns ``(text, new_pos)``; handles the Huffman flag, multi-byte
    length prefixes and static Huffman decoding.
    """
    if pos >= len(buf):
        raise HpackError("unexpected end of buffer while reading string")
    first = buf[pos]
    huffman = bool(first & 0x80)
    length, pos = decode_int(buf, pos, 7)
    end = pos + length
    if length < 0 or end > len(buf):
        raise HpackError("truncated header field string")
    raw = buf[pos:end]
    if huffman:
        raw = HUFFMAN_DECODER.decode(raw)
    try:
        return raw.decode("utf-8"), end
    except UnicodeDecodeError as exc:
        raise HpackError(
            f"header field string is not valid UTF-8: {exc}") from exc


class HpackDecoder:
    """Stateful HPACK decoder for one HTTP/2 connection."""

    def __init__(self, max_header_table_size=4096):
        self.max_size = int(max_header_table_size)
        # Dynamic table, newest entry first (dynamic index 62 == entries[0]).
        self.entries = []
        self.size = 0

    # -- dynamic table ----------------------------------------------------
    @staticmethod
    def _entry_cost(name, value):
        return ENTRY_OVERHEAD + len(name.encode("utf-8")) + len(value.encode("utf-8"))

    def _evict_until_fits(self):
        while self.size > self.max_size and self.entries:
            name, value = self.entries.pop()  # oldest = tail
            self.size -= self._entry_cost(name, value)

    def _add_entry(self, name, value):
        cost = self._entry_cost(name, value)
        if cost > self.max_size:
            # RFC 7541 4.2: an entry larger than the whole table causes the
            # table to be emptied and the entry is not inserted.
            self.entries.clear()
            self.size = 0
            return
        self.entries.insert(0, (name, value))
        self.size += cost
        self._evict_until_fits()

    def _set_table_size(self, new_size):
        if new_size < 0:
            raise HpackError("negative dynamic table size")
        self.max_size = new_size
        self._evict_until_fits()

    def _lookup(self, idx):
        """Return the ``(name, value)`` entry for a full table index."""
        if 1 <= idx <= len(STATIC_TABLE):
            return STATIC_TABLE[idx - 1]
        dynamic_pos = idx - 62
        if 0 <= dynamic_pos < len(self.entries):
            return self.entries[dynamic_pos]
        raise HpackError(f"header index {idx} is out of range")

    def _lookup_name(self, idx):
        return self._lookup(idx)[0]

    # -- literal strings --------------------------------------------------
    def _read_string(self, data, pos):
        return decode_string(data, pos)

    # -- one header block --------------------------------------------------
    def decode_block(self, data, new_protocol_limit=None):
        if isinstance(data, str):
            data = bytes.fromhex(data)
        if new_protocol_limit is not None:
            try:
                limit = int(new_protocol_limit)
            except (TypeError, ValueError) as exc:
                raise HpackError("invalid max_header_table_size") from exc
            self._set_table_size(limit)

        headers = []
        never_indexed = []
        pos = 0
        while pos < len(data):
            first = data[pos]
            if first & 0x80:
                # 1... Indexed Header Field (7-bit prefix).
                idx, pos = decode_int(data, pos, 7)
                if idx == 0:
                    raise HpackError("indexed header field references index 0")
                name, value = self._lookup(idx)
                headers.append([name, value])

            elif (first & 0xC0) == 0x40:
                # 01...... Literal Header Field with Incremental Indexing
                # (6-bit prefix).
                idx, pos = decode_int(data, pos, 6)
                if idx == 0:
                    name, pos = self._read_string(data, pos)
                else:
                    name = self._lookup_name(idx)
                value, pos = self._read_string(data, pos)
                headers.append([name, value])
                self._add_entry(name, value)

            elif (first & 0xE0) == 0x20:
                # 001..... Dynamic Table Size Update (5-bit prefix).  RFC
                # 7541 6.3 requires it to be the first representation.
                if pos != 0:
                    raise HpackError(
                        "dynamic table size update must be the first "
                        "representation in a header block")
                new_size, pos = decode_int(data, pos, 5)
                if new_size > self.max_size:
                    raise HpackError(
                        f"dynamic table size update to {new_size} exceeds "
                        f"the configured maximum {self.max_size}")
                self._set_table_size(new_size)

            elif (first & 0xF0) == 0x10:
                # 0001.... Literal Header Field Never Indexed (4-bit prefix).
                idx, pos = decode_int(data, pos, 4)
                if idx == 0:
                    name, pos = self._read_string(data, pos)
                else:
                    name = self._lookup_name(idx)
                value, pos = self._read_string(data, pos)
                never_indexed.append(len(headers))
                headers.append([name, value])

            else:
                # 0000.... Literal Header Field without Indexing (4-bit
                # prefix).
                idx, pos = decode_int(data, pos, 4)
                if idx == 0:
                    name, pos = self._read_string(data, pos)
                else:
                    name = self._lookup_name(idx)
                value, pos = self._read_string(data, pos)
                headers.append([name, value])

        return {
            "headers": headers,
            "never_indexed": never_indexed,
            "table_size": self.size,
            "max_table_size": self.max_size,
            "dynamic_entries": len(self.entries),
        }


def decode_session(payload):
    """Decode a JSON session description; never raise for protocol errors."""
    name = str(payload.get("name", "unnamed"))
    try:
        frames = payload.get("frames")
        if not isinstance(frames, list):
            raise HpackError("frames must be a list")
        decoder = HpackDecoder(payload.get("max_header_table_size", 4096))
        out_frames = []
        for frame in frames:
            if not isinstance(frame, dict):
                raise HpackError("each frame must be a JSON object")
            raw = bytes.fromhex(str(frame.get("hex", "")))
            out_frames.append(
                decoder.decode_block(raw, frame.get("max_header_table_size")))
        return {
            "name": name,
            "valid": True,
            "error": None,
            "frames": out_frames,
            "dynamic_table": [[key, val] for key, val in decoder.entries],
            "dynamic_table_size": decoder.size,
            "max_table_size": decoder.max_size,
        }
    except (HpackError, ValueError, TypeError) as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "frames": [],
            "dynamic_table": [],
            "dynamic_table_size": 0,
            "max_table_size": 0,
        }

