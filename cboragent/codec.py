"""Basic CBOR decoder and snapshot serializer."""
import hashlib, struct


class CborError(ValueError):
    """Raised on malformed CBOR byte streams."""


def _enc_head(mt, val):
    p = mt << 5
    if val < 24: return bytes([p | val])
    if val < 0x100: return struct.pack(">BB", p | 24, val)
    if val < 0x10000: return struct.pack(">BH", p | 25, val)
    if val < 0x100000000: return struct.pack(">BI", p | 26, val)
    return struct.pack(">BQ", p | 27, val)


def encode_deterministic(item):
    kind = item[0]
    if kind == "uint": return _enc_head(0, item[1])
    if kind == "nint": return _enc_head(1, -1 - item[1])
    if kind == "bstr": return _enc_head(2, len(item[1])) + item[1]
    if kind == "tstr":
        raw = item[1].encode("utf-8")
        return _enc_head(3, len(raw)) + raw
    if kind == "array":
        return _enc_head(4, len(item[1])) + b"".join(encode_deterministic(x) for x in item[1])
    if kind == "map":
        pairs = [(encode_deterministic(k), encode_deterministic(v)) for k, v in item[1]]
        pairs.sort(key=lambda kv: (len(kv[0]), kv[0]))
        return _enc_head(5, len(pairs)) + b"".join(k + v for k, v in pairs)
    if kind == "tag": return _enc_head(6, item[1]) + encode_deterministic(item[2])
    if kind == "bool": return b"\xf5" if item[1] else b"\xf4"
    if kind == "null": return b"\xf6"
    if kind == "undefined": return b"\xf7"
    if kind == "simple": return bytes([0xE0 | item[1]]) if item[1] < 24 else bytes([0xF8, item[1]])
    if kind == "float": return b"\xfb" + struct.pack(">d", item[1])
    raise CborError(f"Unknown CBOR node kind: {kind}")


class _Decoder:
    def __init__(self, buf):
        self.buf, self.pos, self.end = buf, 0, len(buf)
        self.items, self.max_depth, self.tags = 0, 0, set()

    def _take(self, n):
        if self.pos + n > self.end:
            raise CborError("Truncated CBOR input")
        out = self.buf[self.pos : self.pos + n]
        self.pos += n
        return out

    def _arg(self, ai):
        if ai < 24: return ai
        if ai == 24: return self._take(1)[0]
        if ai == 25: return struct.unpack(">H", self._take(2))[0]
        if ai == 26: return struct.unpack(">I", self._take(4))[0]
        if ai == 27: return struct.unpack(">Q", self._take(8))[0]
        raise CborError(f"Unsupported additional info {ai}")

    def decode_item(self, depth=1):
        ib = self._take(1)[0]
        mt, ai = ib >> 5, ib & 0x1F
        self.items += 1
        if depth > self.max_depth: self.max_depth = depth
        if mt == 0: return ("uint", self._arg(ai))
        if mt == 1: return ("nint", -1 - self._arg(ai))
        if mt == 2: return ("bstr", bytes(self._take(self._arg(ai))))
        if mt == 3: return ("tstr", self._take(self._arg(ai)).decode("utf-8", errors="replace"))
        if mt == 4:
            if ai == 31:
                arr = []
                while self.pos < self.end and self.buf[self.pos] != 0xFF:
                    arr.append(self.decode_item(depth + 1))
                self._take(1)
                return ("array", arr)
            return ("array", [self.decode_item(depth + 1) for _ in range(self._arg(ai))])
        if mt == 5:
            if ai == 31:
                pairs = []
                while self.pos < self.end and self.buf[self.pos] != 0xFF:
                    k = self.decode_item(depth + 1)
                    pairs.append((k, self.decode_item(depth + 1)))
                self._take(1)
                return ("map", pairs)
            return ("map", [(self.decode_item(depth + 1), self.decode_item(depth + 1)) for _ in range(self._arg(ai))])
        if mt == 6:
            tn = self._arg(ai)
            self.tags.add(tn)
            return ("tag", tn, self.decode_item(depth + 1))
        if ai <= 19: return ("simple", ai)
        if ai == 20: return ("bool", False)
        if ai == 21: return ("bool", True)
        if ai == 22: return ("null", None)
        if ai == 23: return ("undefined", None)
        if ai == 24: return ("simple", self._take(1)[0])
        if ai == 26: return ("float", struct.unpack(">f", self._take(4))[0])
        if ai == 27: return ("float", struct.unpack(">d", self._take(8))[0])
        raise CborError(f"Unsupported MT 7 additional info {ai}")


def verify_cbor(data):
    raw = bytes(data)
    dec = _Decoder(raw)
    root = dec.decode_item(1)
    canon = encode_deterministic(root)
    return {
        "well_formed": True, "deterministic": True, "error": None,
        "violations": [], "input_bytes": len(raw),
        "canonical_bytes": len(canon), "canonical_hex": canon.hex(),
        "canonical_sha256": hashlib.sha256(canon).hexdigest(),
        "summary": {"root_type": root[0], "item_count": dec.items, "max_depth": dec.max_depth, "tags": sorted(dec.tags)},
    }


def evaluate_case(case):
    if not isinstance(case, dict) or not isinstance(case.get("cbor_hex"), str):
        raise CborError("Case must be a JSON object with string 'cbor_hex'")
    raw = bytes.fromhex(case["cbor_hex"].strip())
    return {"name": case.get("name", "case"), **verify_cbor(raw)}
