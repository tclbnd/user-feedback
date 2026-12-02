"""CBOR (RFC 8949) decoder, RFC 8949 section 4.2 Core Deterministic
Encoding validator, and canonical re-encoder for Agent state snapshots.

The decoder produces a small tagged-tuple IR:

    ("uint", n)                 -- n >= 0
    ("nint", -n)                -- negative value (n >= 1)
    ("bstr", bytes)
    ("tstr", str)               -- strict UTF-8
    ("array", [node, ...])
    ("map", [(key_node, value_node), ...])
    ("tag", tag_number, content_node)
    ("bool", bool) / ("null", None) / ("undefined", None)
    ("simple", n)               -- n in 0..255
    ("float", float)            -- always a Python (binary64) float

``encode_deterministic`` accepts either that IR or ordinary Python values
(dict / list / tuple / str / bytes / int / float / bool / None).
"""
import hashlib
import math
import struct


class CborError(ValueError):
    """Raised on malformed CBOR byte streams."""


# RFC 8949 section 4.2: every NaN is represented by the single canonical
# binary16 NaN encoding 0xf9 0x7e 0x00.
CANONICAL_NAN_BYTES = b"\xf9\x7e\x00"

_MT_NAMES = {
    0: "unsigned integer",
    1: "negative integer",
    2: "byte string length",
    3: "text string length",
    4: "array length",
    5: "map length",
    6: "tag number",
}

_IR_KINDS = {
    "uint", "nint", "bstr", "tstr", "array", "map", "tag",
    "bool", "null", "undefined", "simple", "float",
}


def _enc_head(mt, val):
    """Encode a major-type head with the shortest possible argument."""
    p = mt << 5
    if val < 24:
        return bytes([p | val])
    if val < 0x100:
        return struct.pack(">BB", p | 24, val)
    if val < 0x10000:
        return struct.pack(">BH", p | 25, val)
    if val < 0x100000000:
        return struct.pack(">BI", p | 26, val)
    return struct.pack(">BQ", p | 27, val)


def _canonical_float(value):
    """Shortest lossless IEEE 754 encoding of a Python float (RFC 8949 §4.2).

    Tries binary16 then binary32 and only falls back to binary64 when the
    narrower format cannot round-trip the value exactly.  Negative zero keeps
    its sign (``0xf98000``); every NaN (any payload/sign) collapses to the
    canonical NaN ``0xf97e00``.
    """
    if math.isnan(value):
        return CANONICAL_NAN_BYTES
    if value == 0.0:
        return b"\xf9\x80\x00" if math.copysign(1.0, value) < 0 else b"\xf9\x00\x00"
    for fmt, head in (">e", 0xF9), (">f", 0xFA):
        try:
            packed = struct.pack(fmt, value)
        except (OverflowError, struct.error):
            continue
        if struct.unpack(fmt, packed)[0] == value:
            return bytes([head]) + packed
    return b"\xfb" + struct.pack(">d", value)


def _encode_simple(n):
    n = int(n)
    if not 0 <= n <= 255:
        raise CborError(f"Simple value out of range (0..255): {n}")
    if n < 24:
        return bytes([0xE0 | n])
    return bytes([0xF8, n])


def _encode_map(pairs):
    """Encode a map with RFC 8949 §4.2.1 bytewise lexicographic key order.

    Keys are canonicalized first and then ordered by the raw bytes of their
    canonical encodings -- plain bytewise lexicographic order, NOT the
    length-first ordering of RFC 7049 canonical encoding.
    """
    encoded = [(_encode_node(k), _encode_node(v)) for k, v in pairs]
    encoded.sort(key=lambda kv: kv[0])
    body = b"".join(k + v for k, v in encoded)
    return _enc_head(5, len(encoded)) + body


def _encode_node(item):
    # Decoder IR nodes are tagged tuples whose first element is a kind name.
    # Any tuple headed by a string is treated as IR; unknown kinds raise.
    if isinstance(item, tuple) and item and isinstance(item[0], str):
        kind = item[0]
        if kind == "uint":
            return _enc_head(0, item[1])
        if kind == "nint":
            return _enc_head(1, -1 - item[1])
        if kind == "bstr":
            raw = bytes(item[1])
            return _enc_head(2, len(raw)) + raw
        if kind == "tstr":
            raw = item[1].encode("utf-8")
            return _enc_head(3, len(raw)) + raw
        if kind == "array":
            body = b"".join(_encode_node(x) for x in item[1])
            return _enc_head(4, len(item[1])) + body
        if kind == "map":
            return _encode_map(item[1])
        if kind == "tag":
            return _enc_head(6, item[1]) + _encode_node(item[2])
        if kind == "bool":
            return b"\xf5" if item[1] else b"\xf4"
        if kind == "null":
            return b"\xf6"
        if kind == "undefined":
            return b"\xf7"
        if kind == "simple":
            return _encode_simple(item[1])
        if kind == "float":
            return _canonical_float(item[1])
        raise CborError(f"Unknown CBOR node kind: {kind}")

    # Ordinary Python values.
    if item is None:
        return b"\xf6"
    if isinstance(item, bool):
        return b"\xf5" if item else b"\xf4"
    if isinstance(item, int):
        return _enc_head(0, item) if item >= 0 else _enc_head(1, -1 - item)
    if isinstance(item, float):
        return _canonical_float(item)
    if isinstance(item, str):
        raw = item.encode("utf-8")
        return _enc_head(3, len(raw)) + raw
    if isinstance(item, (bytes, bytearray)):
        raw = bytes(item)
        return _enc_head(2, len(raw)) + raw
    if isinstance(item, dict):
        return _encode_map(list(item.items()))
    if isinstance(item, (list, tuple)):
        body = b"".join(_encode_node(x) for x in item)
        return _enc_head(4, len(item)) + body
    raise CborError(f"Cannot encode value of type {type(item).__name__} as CBOR")


def encode_deterministic(item):
    """Canonically encode a decoder IR node or a native Python value."""
    return _encode_node(item)


class _Decoder:
    """Strict RFC 8949 decoder.

    Syntax errors raise :class:`CborError`.  Determinism defects that do not
    make the stream malformed (non-minimal arguments, indefinite items,
    non-shortest floats, non-canonical NaNs) are recorded in ``violations``.
    """

    def __init__(self, buf):
        self.buf = bytes(buf)
        self.pos = 0
        self.end = len(self.buf)
        self.items = 0
        self.max_depth = 0
        self.tags = set()
        self.violations = []

    def _take(self, n):
        if self.pos + n > self.end:
            raise CborError(
                f"Truncated CBOR input at offset {self.pos}: need {n} byte(s), "
                f"only {self.end - self.pos} remain"
            )
        out = self.buf[self.pos:self.pos + n]
        self.pos += n
        return out

    def _violation(self, code, message):
        self.violations.append({"code": code, "message": message})

    def _read_arg(self, mt, ai, head_pos, path):
        """Read an integer argument and flag non-shortest encodings."""
        if ai < 24:
            return ai
        if ai == 24:
            v = self._take(1)[0]
            if v < 24:
                minimal_head = _enc_head(mt, v)[0]
                self._violation(
                    "NON_MINIMAL_ARG",
                    f"Non-minimal {_MT_NAMES.get(mt, 'argument')} at offset {head_pos} "
                    f"({path}): value {v} uses the 1-byte argument form "
                    f"0x{mt << 5 | 24:02x} 0x{v:02x}, but the shortest encoding is "
                    f"single byte 0x{minimal_head:02x}",
                )
            return v
        if ai == 25:
            v = struct.unpack(">H", self._take(2))[0]
            if v < 0x100:
                self._violation(
                    "NON_MINIMAL_ARG",
                    f"Non-minimal {_MT_NAMES.get(mt, 'argument')} at offset {head_pos} "
                    f"({path}): value {v} uses the 2-byte argument form but fits in a "
                    f"shorter one",
                )
            return v
        if ai == 26:
            v = struct.unpack(">I", self._take(4))[0]
            if v < 0x10000:
                self._violation(
                    "NON_MINIMAL_ARG",
                    f"Non-minimal {_MT_NAMES.get(mt, 'argument')} at offset {head_pos} "
                    f"({path}): value {v} uses the 4-byte argument form but fits in a "
                    f"shorter one",
                )
            return v
        if ai == 27:
            v = struct.unpack(">Q", self._take(8))[0]
            if v < 0x100000000:
                self._violation(
                    "NON_MINIMAL_ARG",
                    f"Non-minimal {_MT_NAMES.get(mt, 'argument')} at offset {head_pos} "
                    f"({path}): value {v} uses the 8-byte argument form but fits in a "
                    f"shorter one",
                )
            return v
        # ai 28..30 are reserved; ai 31 is only handled by the indefinite
        # container branches / the break-marker path.
        raise CborError(
            f"Reserved additional information {ai} at offset {head_pos} "
            f"(major type {mt}, path {path})"
        )

    def _expect_break(self, head_pos, what, path):
        if self.pos >= self.end:
            raise CborError(
                f"Truncated indefinite {what} started at offset {head_pos} ({path}): "
                f"missing break marker 0xff"
            )
        marker = self._take(1)[0]
        if marker != 0xFF:
            raise CborError(
                f"Expected break marker 0xff for indefinite {what} at offset "
                f"{head_pos} ({path}), found 0x{marker:02x} at offset {self.pos - 1}"
            )

    def _check_float(self, head_pos, path, value):
        raw_item = self.buf[head_pos:self.pos]
        canon = _canonical_float(value)
        if raw_item == canon:
            return
        if math.isnan(value):
            self._violation(
                "NON_CANONICAL_NAN",
                f"Non-canonical NaN at offset {head_pos} ({path}): RFC 8949 §4.2 "
                f"requires the canonical NaN 0xf97e00, but got 0x{raw_item.hex()}",
            )
        else:
            self._violation(
                "NON_MINIMAL_FLOAT",
                f"Non-minimal float at offset {head_pos} ({path}): encoding "
                f"0x{raw_item.hex()} cannot be the shortest lossless form; canonical "
                f"encoding is 0x{canon.hex()}",
            )

    def decode_item(self, depth=1, path="$"):
        head_pos = self.pos
        ib = self._take(1)[0]
        mt, ai = ib >> 5, ib & 0x1F
        self.items += 1
        if depth > self.max_depth:
            self.max_depth = depth

        if mt == 0:
            return ("uint", self._read_arg(mt, ai, head_pos, path))
        if mt == 1:
            return ("nint", -1 - self._read_arg(mt, ai, head_pos, path))
        if mt == 2:
            return self._decode_bstr(ai, head_pos, depth, path)
        if mt == 3:
            return self._decode_tstr(ai, head_pos, depth, path)
        if mt == 4:
            return self._decode_array(ai, head_pos, depth, path)
        if mt == 5:
            return self._decode_map(ai, head_pos, depth, path)
        if mt == 6:
            tag_number = self._read_arg(mt, ai, head_pos, path)
            self.tags.add(tag_number)
            return ("tag", tag_number, self.decode_item(depth + 1, f"{path}.tag{tag_number}"))
        return self._decode_mt7(ai, head_pos, path)

    def _decode_bstr(self, ai, head_pos, depth, path):
        if ai == 31:
            self._violation(
                "INDEFINITE_LENGTH",
                f"Indefinite-length byte string at offset {head_pos} ({path}): "
                f"RFC 8949 §4.2 forbids indefinite-length items in Core "
                f"Deterministic Encoding",
            )
            chunks = []
            index = 0
            while True:
                if self.pos < self.end and self.buf[self.pos] == 0xFF:
                    self._expect_break(head_pos, "byte string", path)
                    break
                chunk = self.decode_item(depth + 1, f"{path}.chunk[{index}]")
                if chunk[0] != "bstr":
                    raise CborError(
                        f"Indefinite byte string at offset {head_pos} ({path}) contains "
                        f"a non-byte-string chunk ({chunk[0]})"
                    )
                chunks.append(chunk[1])
                index += 1
            return ("bstr", b"".join(chunks))
        length = self._read_arg(2, ai, head_pos, path)
        return ("bstr", bytes(self._take(length)))

    def _decode_tstr(self, ai, head_pos, depth, path):
        if ai == 31:
            self._violation(
                "INDEFINITE_LENGTH",
                f"Indefinite-length text string at offset {head_pos} ({path}): "
                f"RFC 8949 §4.2 forbids indefinite-length items in Core "
                f"Deterministic Encoding",
            )
            parts = []
            index = 0
            while True:
                if self.pos < self.end and self.buf[self.pos] == 0xFF:
                    self._expect_break(head_pos, "text string", path)
                    break
                chunk = self.decode_item(depth + 1, f"{path}.chunk[{index}]")
                if chunk[0] != "tstr":
                    raise CborError(
                        f"Indefinite text string at offset {head_pos} ({path}) contains "
                        f"a non-text-string chunk ({chunk[0]})"
                    )
                parts.append(chunk[1])
                index += 1
            return ("tstr", "".join(parts))
        length = self._read_arg(3, ai, head_pos, path)
        raw = self._take(length)
        try:
            return ("tstr", raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise CborError(
                f"Invalid UTF-8 text string at offset {head_pos} ({path}): {exc}"
            ) from exc

    def _decode_array(self, ai, head_pos, depth, path):
        if ai == 31:
            self._violation(
                "INDEFINITE_LENGTH",
                f"Indefinite-length array at offset {head_pos} ({path}): RFC 8949 "
                f"§4.2 forbids indefinite-length items in Core Deterministic Encoding",
            )
            items = []
            index = 0
            while True:
                if self.pos < self.end and self.buf[self.pos] == 0xFF:
                    self._expect_break(head_pos, "array", path)
                    break
                items.append(self.decode_item(depth + 1, f"{path}[{index}]"))
                index += 1
            return ("array", items)
        length = self._read_arg(4, ai, head_pos, path)
        return ("array", [self.decode_item(depth + 1, f"{path}[{i}]") for i in range(length)])

    def _decode_map(self, ai, head_pos, depth, path):
        if ai == 31:
            self._violation(
                "INDEFINITE_LENGTH",
                f"Indefinite-length map at offset {head_pos} ({path}): RFC 8949 "
                f"§4.2 forbids indefinite-length items in Core Deterministic Encoding",
            )
            pairs = []
            index = 0
            while True:
                if self.pos < self.end and self.buf[self.pos] == 0xFF:
                    self._expect_break(head_pos, "map", path)
                    break
                key_path = f"{path}.map[{index}].key"
                value_path = f"{path}.map[{index}].value"
                key = self.decode_item(depth + 1, key_path)
                if self.pos < self.end and self.buf[self.pos] == 0xFF:
                    raise CborError(
                        f"Odd indefinite map at offset {head_pos} ({path}): key pair "
                        f"{index} has no value (break marker at offset {self.pos})"
                    )
                value = self.decode_item(depth + 1, value_path)
                pairs.append((key, value))
                index += 1
            return ("map", pairs)
        length = self._read_arg(5, ai, head_pos, path)
        pairs = []
        for i in range(length):
            key = self.decode_item(depth + 1, f"{path}.map[{i}].key")
            value = self.decode_item(depth + 1, f"{path}.map[{i}].value")
            pairs.append((key, value))
        return ("map", pairs)

    def _decode_mt7(self, ai, head_pos, path):
        if ai <= 19:
            return ("simple", ai)
        if ai == 20:
            return ("bool", False)
        if ai == 21:
            return ("bool", True)
        if ai == 22:
            return ("null", None)
        if ai == 23:
            return ("undefined", None)
        if ai == 24:
            simple_value = self._take(1)[0]
            # The one-byte simple-value form is only defined for 32..255:
            # 0..19 have direct encodings, 20..23 are the fixed constants,
            # and 24..31 are reserved (RFC 8949 §3.3).
            if simple_value < 32:
                raise CborError(
                    f"Illegal simple value 0x{simple_value:02x} at offset {head_pos} "
                    f"({path}): the 0xf8 one-byte simple encoding is only valid for "
                    f"values 32..255; values below 32 are non-canonical or reserved"
                )
            return ("simple", simple_value)
        if ai == 25:
            payload = self._take(2)
            value = struct.unpack(">e", payload)[0]
            self._check_float(head_pos, path, value)
            return ("float", value)
        if ai == 26:
            payload = self._take(4)
            value = struct.unpack(">f", payload)[0]
            self._check_float(head_pos, path, value)
            return ("float", value)
        if ai == 27:
            payload = self._take(8)
            value = struct.unpack(">d", payload)[0]
            self._check_float(head_pos, path, value)
            return ("float", value)
        if ai == 31:
            # 0xff is the break marker; indefinite containers consume it
            # themselves, so reaching here means a break in item position.
            raise CborError(
                f"Unexpected break marker 0xff at offset {head_pos} ({path}); "
                f"break is only valid inside an indefinite-length item"
            )
        # ai 28..30 are reserved additional information values.
        raise CborError(
            f"Reserved major-type-7 additional information {ai} at offset {head_pos} "
            f"({path})"
        )


def _check_map_keys(node, path, violations):
    """Recursively enforce RFC 8949 §4.2.1 unique, bytewise-sorted map keys."""
    kind = node[0]
    if kind == "map":
        pairs = node[1]
        canonical_keys = []
        first_seen = {}
        for index, (key, value) in enumerate(pairs):
            canonical_key = encode_deterministic(key)
            canonical_keys.append(canonical_key)
            if canonical_key in first_seen:
                violations.append({
                    "code": "DUPLICATE_MAP_KEY",
                    "message": (
                        f"Duplicate map key at {path}: canonical key "
                        f"0x{canonical_key.hex()} first appeared at pair "
                        f"{first_seen[canonical_key]} and repeats at pair {index}"
                    ),
                })
            else:
                first_seen[canonical_key] = index
            _check_map_keys(key, f"{path}.map[{index}].key", violations)
            _check_map_keys(value, f"{path}.map[{index}].value", violations)
        if canonical_keys != sorted(canonical_keys):
            violations.append({
                "code": "UNSORTED_MAP_KEYS",
                "message": (
                    f"Map at {path} is not ordered by bytewise lexicographic order "
                    f"of its canonical encoded keys (RFC 8949 §4.2.1)"
                ),
            })
    elif kind == "array":
        for index, child in enumerate(node[1]):
            _check_map_keys(child, f"{path}[{index}]", violations)
    elif kind == "tag":
        _check_map_keys(node[2], f"{path}.tag{node[1]}", violations)


def _summary(dec, root):
    return {
        "root_type": root[0],
        "item_count": dec.items,
        "max_depth": dec.max_depth,
        "tags": sorted(dec.tags),
    }


def _malformed_report(name, input_bytes, error):
    return {
        "name": name,
        "well_formed": False,
        "deterministic": False,
        "error": error,
        "violations": [],
        "input_bytes": input_bytes,
        "canonical_bytes": 0,
        "canonical_hex": None,
        "canonical_sha256": None,
        "summary": None,
    }


def verify_cbor(data):
    """Decode and validate CBOR ``data``.

    Returns the validation report dict.  Malformed byte streams raise
    :class:`CborError`; well-formed but non-deterministic streams return a
    report with ``deterministic=False`` and a non-empty ``violations`` list.
    """
    raw = bytes(data)
    dec = _Decoder(raw)
    root = dec.decode_item(1)
    if dec.pos != dec.end:
        raise CborError(
            f"Trailing {dec.end - dec.pos} byte(s) after the root CBOR item "
            f"(root ends at offset {dec.pos}, stream length {dec.end})"
        )

    violations = list(dec.violations)
    _check_map_keys(root, "$", violations)

    report = {
        "well_formed": True,
        "deterministic": not violations,
        "error": None,
        "violations": violations,
        "input_bytes": len(raw),
        "summary": _summary(dec, root),
    }

    if any(v["code"] == "DUPLICATE_MAP_KEY" for v in violations):
        # The contract: no canonical bytes are emitted when map keys repeat,
        # because no deterministic encoding of the ambiguous map exists.
        report.update({
            "canonical_bytes": 0,
            "canonical_hex": None,
            "canonical_sha256": None,
        })
        return report

    canon = encode_deterministic(root)
    report.update({
        "canonical_bytes": len(canon),
        "canonical_hex": canon.hex(),
        "canonical_sha256": hashlib.sha256(canon).hexdigest(),
    })
    return report


def evaluate_case(case):
    """Evaluate a JSON case object ``{"name": ..., "cbor_hex": ...}``.

    Unlike :func:`verify_cbor`, malformed input is returned as a structured
    ``well_formed: False`` report instead of raising, so the CLI always gets a
    serializable report.
    """
    if not isinstance(case, dict) or not isinstance(case.get("cbor_hex"), str):
        raise CborError("Case must be a JSON object with string 'cbor_hex'")
    name = case.get("name", "case")
    try:
        raw = bytes.fromhex(case["cbor_hex"].strip())
    except ValueError as exc:
        return _malformed_report(name, 0, f"Invalid hexadecimal cbor_hex: {exc}")
    try:
        report = verify_cbor(raw)
    except CborError as exc:
        return _malformed_report(name, len(raw), str(exc))
    return {"name": name, **report}
