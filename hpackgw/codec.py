"""Basic HTTP/2 HPACK header block decoder."""

STATIC_TABLE = (
    (":authority", ""), (":method", "GET"), (":method", "POST"), (":path", "/"),
    (":path", "/index.html"), (":scheme", "http"), (":scheme", "https"), (":status", "200"),
    (":status", "204"), (":status", "206"), (":status", "304"), (":status", "400"),
    (":status", "404"), (":status", "500"), ("accept-charset", ""), ("accept-encoding", "gzip, deflate"),
)


class HpackError(ValueError):
    """Raised when header block decoding fails."""


def decode_int(buf, pos, prefix_bits):
    if pos >= len(buf):
        raise HpackError("unexpected end of buffer")
    mask = (1 << prefix_bits) - 1
    return buf[pos] & mask, pos + 1


def decode_string(buf, pos):
    if pos >= len(buf):
        raise HpackError("unexpected end of string")
    if buf[pos] & 0x80:
        raise HpackError("huffman string decoding unavailable")
    length, pos = decode_int(buf, pos, 7)
    end = pos + length
    if end > len(buf):
        raise HpackError("truncated string")
    return buf[pos:end].decode("utf-8"), end


class HpackDecoder:
    def __init__(self, max_header_table_size=4096):
        self.max_size = max_header_table_size
        self.entries = []
        self.size = 0

    def _lookup(self, idx):
        if 1 <= idx <= len(STATIC_TABLE):
            return STATIC_TABLE[idx - 1]
        d_idx = idx - 62
        if 0 <= d_idx < len(self.entries):
            return self.entries[d_idx]
        raise HpackError(f"unknown index {idx}")

    def decode_block(self, data, new_protocol_limit=None):
        headers = []
        pos = 0
        while pos < len(data):
            b = data[pos]
            if b & 0x80:
                idx, pos = decode_int(data, pos, 7)
                name, val = self._lookup(idx)
                headers.append([name, val])
            elif b & 0x40:
                idx, pos = decode_int(data, pos, 6)
                name = self._lookup(idx)[0] if idx > 0 else None
                if name is None:
                    name, pos = decode_string(data, pos)
                val, pos = decode_string(data, pos)
                headers.append([name, val])
                self.entries.insert(0, (name, val))
                self.size += len(name.encode("utf-8")) + len(val.encode("utf-8")) + 32
            elif b & 0x20:
                new_size, pos = decode_int(data, pos, 5)
                self.max_size = new_size
            else:
                idx, pos = decode_int(data, pos, 4)
                name = self._lookup(idx)[0] if idx > 0 else None
                if name is None:
                    name, pos = decode_string(data, pos)
                val, pos = decode_string(data, pos)
                headers.append([name, val])
        return {
            "headers": headers,
            "never_indexed": [],
            "table_size": self.size,
            "max_table_size": self.max_size,
            "dynamic_entries": len(self.entries),
        }


def decode_session(payload):
    name = str(payload.get("name", "unnamed"))
    try:
        frames = payload.get("frames")
        if not isinstance(frames, list):
            raise HpackError("frames must be a list")
        dec = HpackDecoder(payload.get("max_header_table_size", 4096))
        out_frames = []
        for frame in frames:
            raw = bytes.fromhex(frame["hex"])
            out_frames.append(dec.decode_block(raw, frame.get("max_header_table_size")))
        return {
            "name": name, "valid": True, "error": None, "frames": out_frames,
            "dynamic_table": [[k, v] for k, v in dec.entries],
            "dynamic_table_size": dec.size, "max_table_size": dec.max_size,
        }
    except HpackError as exc:
        return {
            "name": name, "valid": False, "error": str(exc), "frames": [],
            "dynamic_table": [], "dynamic_table_size": 0, "max_table_size": 0,
        }
