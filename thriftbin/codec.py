"""Thrift Compact Protocol replay codec for bare struct snapshots.

Implements the Apache Thrift Compact Protocol wire format used by the
gateway replay tool:

* field headers with the short delta/type form and the long (zero-delta,
  zig-zag field id) form;
* scalars: bool (carried by the header nibble), byte, i16/i32/i64
  (zig-zag varint), double (little-endian IEEE-754), string/binary/uuid
  (varint length prefix);
* nested structs (terminated by the STOP byte);
* list/set (packed size + element type header) and map (varint size plus
  a packed key/value type byte).

``replay(fixture)`` is the only public entry point.  It never raises for a
bad fixture/wire/value: it returns a JSON-serialisable report of the form
``{"hex": ..., "error": None}``, ``{"value": ..., "error": None}`` or
``{"error": <CODE>}``.  Only the Python standard library is used.
"""

import struct
import sys
import uuid as _uuid

# Deep but bounded records are handled by the explicit nesting guard; raise
# the interpreter ceiling so recursive descent cannot blow the stack before
# the guard fires.
sys.setrecursionlimit(10000)

__all__ = ["replay", "CodecError", "ERROR_CODES"]

# ---------------------------------------------------------------------------
# Compact protocol wire type ids
# ---------------------------------------------------------------------------

CT_STOP = 0x00
CT_BOOL_TRUE = 0x01
CT_BOOL_FALSE = 0x02
CT_BYTE = 0x03
CT_I16 = 0x04
CT_I32 = 0x05
CT_I64 = 0x06
CT_DOUBLE = 0x07
CT_BINARY = 0x08
CT_LIST = 0x09
CT_SET = 0x0A
CT_MAP = 0x0B
CT_STRUCT = 0x0C

#: Maximum number of nested struct/collection frames.  Legitimate gateway
#: snapshots are only a few levels deep; anything beyond this is a
#: nesting-limit failure.
MAX_NESTING = 64

#: A 64-bit LEB128 varint needs at most 10 bytes.
MAX_VARINT_BYTES = 10

ERROR_CODES = (
    "INVALID_FIXTURE",
    "INVALID_SCHEMA",
    "INVALID_VALUE",
    "INVALID_WIRE",
    "INVALID_UTF8",
    "INTEGER_OVERFLOW",
    "TRUNCATED",
    "TRAILING_BYTES",
    "TYPE_MISMATCH",
    "MISSING_REQUIRED",
    "UNKNOWN_FIELD",
    "NESTING_LIMIT",
)

_SPECIAL_FLOATS = {
    "NaN": float("nan"),
    "Infinity": float("inf"),
    "-Infinity": float("-inf"),
}

#: Zig-zag encoded signed integer kinds and their width in bits.
ZIGZAG_BITS = {
    "i16": 16,
    "i32": 32,
    "i64": 64,
}

#: Raw 8-bit signed byte kinds (CT_BYTE carries the byte directly, without
#: zig-zag varint encoding).
BYTE_KINDS = ("byte", "i8")

#: Wire type nibble for scalar kinds.  ``bool`` maps to BOOLEAN_TRUE as the
#: nominal marker used inside collection headers; struct bool fields carry
#: the actual value (TRUE/FALSE) in their own header nibble.
SCALAR_WIRE = {
    "bool": CT_BOOL_TRUE,
    "byte": CT_BYTE,
    "i8": CT_BYTE,
    "i16": CT_I16,
    "i32": CT_I32,
    "i64": CT_I64,
    "double": CT_DOUBLE,
    "string": CT_BINARY,
    "binary": CT_BINARY,
    "uuid": CT_BINARY,
}

COMPOSITE_WIRE = {
    "list": CT_LIST,
    "set": CT_SET,
    "map": CT_MAP,
    "struct": CT_STRUCT,
}


class CodecError(Exception):
    """A structured replay failure carrying one of the documented codes."""

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# ---------------------------------------------------------------------------
# Low-level integer / value helpers
# ---------------------------------------------------------------------------

def zigzag_encode(number, bits):
    """Encode a signed integer as an unsigned zig-zag value."""
    if isinstance(number, bool) or not isinstance(number, int):
        raise CodecError(
            "INVALID_VALUE",
            "expected an integer, got %s" % type(number).__name__,
        )
    low = -(1 << (bits - 1))
    high = (1 << (bits - 1)) - 1
    if number < low or number > high:
        raise CodecError(
            "INTEGER_OVERFLOW",
            "value %d is outside the %d-bit signed range [%d, %d]"
            % (number, bits, low, high),
        )
    return (number << 1) ^ (number >> (bits - 1))


def zigzag_decode(value):
    """Decode an unsigned zig-zag value back to a signed integer."""
    return (value >> 1) ^ -(value & 1)


def wire_nibble(spec):
    """Return the compact type nibble used for a type specification."""
    kind = spec["kind"]
    if kind in SCALAR_WIRE:
        return SCALAR_WIRE[kind]
    return COMPOSITE_WIRE[kind]


def parse_hex_value(value, what):
    """Parse a hex-string value (or raw bytes) into bytes."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str):
        raise CodecError("INVALID_VALUE", "%s must be a hex string" % what)
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise CodecError("INVALID_VALUE", "%s is not valid hexadecimal" % what)


def parse_uuid_value(value):
    """Parse a standard UUID string into its 16 raw bytes."""
    if not isinstance(value, str):
        raise CodecError("INVALID_VALUE", "uuid must be a standard string")
    try:
        return _uuid.UUID(value).bytes
    except (ValueError, TypeError):
        raise CodecError("INVALID_VALUE", "invalid UUID %r" % (value,))


def map_pairs(value):
    """Normalise a map value into a list of ``[key, value]`` pairs.

    The documented representation is an array of key/value pairs.  A plain
    JSON object is also accepted for string-keyed maps.  Each pair may be a
    two-element sequence or a ``{"key": ..., "value": ...}`` object.
    """
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, (list, tuple)):
        pairs = []
        for item in value:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                pairs.append((item[0], item[1]))
            elif isinstance(item, dict) and "key" in item and "value" in item:
                pairs.append((item["key"], item["value"]))
            else:
                raise CodecError(
                    "INVALID_VALUE",
                    "map entries must be [key, value] pairs or "
                    '{"key": ..., "value": ...} objects',
                )
        return pairs
    raise CodecError(
        "INVALID_VALUE",
        "map value must be an array of key/value pairs, got %s"
        % type(value).__name__,
    )


# ---------------------------------------------------------------------------
# Schema validation / normalisation
# ---------------------------------------------------------------------------

#: Maximum nesting accepted while *validating a schema* (much larger than
#: the wire nesting guard so a deliberately deep record can reach the
#: NESTING_LIMIT wire error).
MAX_SCHEMA_DEPTH = 1000


def parse_type(spec, depth=0):
    """Validate a type description and return a normalised type spec."""
    if depth > MAX_SCHEMA_DEPTH:
        raise CodecError("INVALID_SCHEMA", "type nesting exceeds %d levels" % MAX_SCHEMA_DEPTH)

    if isinstance(spec, str):
        if spec in SCALAR_WIRE:
            return {"kind": spec}
        raise CodecError("INVALID_SCHEMA", "unknown scalar type %r" % spec)

    if isinstance(spec, dict):
        type_name = spec.get("type")
        if isinstance(type_name, str) and type_name in SCALAR_WIRE:
            # Allows the explicit {"type": "i32"} shape inside composites.
            return {"kind": type_name}
        if type_name in ("list", "set"):
            if "elem" not in spec:
                raise CodecError("INVALID_SCHEMA", "%s type requires an 'elem' definition" % type_name)
            return {
                "kind": type_name,
                "elem": parse_type(spec["elem"], depth + 1),
            }
        if type_name == "map":
            if "key" not in spec or "value" not in spec:
                raise CodecError("INVALID_SCHEMA", "map type requires 'key' and 'value'")
            return {
                "kind": "map",
                "key": parse_type(spec["key"], depth + 1),
                "value": parse_type(spec["value"], depth + 1),
            }
        if type_name == "struct":
            fields = spec.get("fields")
            if not isinstance(fields, list):
                raise CodecError("INVALID_SCHEMA", "struct type requires a 'fields' array")
            return {
                "kind": "struct",
                "fields": [validate_field(field, depth + 1) for field in fields],
            }
        raise CodecError("INVALID_SCHEMA", "unsupported type specification %r" % (spec,))

    raise CodecError(
        "INVALID_SCHEMA",
        "type must be a type name string or a type object, got %s" % type(spec).__name__,
    )


def validate_field(field, depth=0):
    """Validate one schema field descriptor and return a normalised copy."""
    if not isinstance(field, dict):
        raise CodecError("INVALID_SCHEMA", "each schema field must be an object")

    fid = field.get("id")
    if isinstance(fid, bool) or not isinstance(fid, int):
        raise CodecError("INVALID_SCHEMA", "field id must be an integer, got %r" % (fid,))
    if not (-(1 << 15) <= fid <= (1 << 15) - 1):
        raise CodecError("INVALID_SCHEMA", "field id %d is outside the Thrift i16 range" % fid)

    name = field.get("name")
    if not isinstance(name, str) or not name:
        raise CodecError("INVALID_SCHEMA", "field id %d has an invalid name %r" % (fid, name))

    if "type" not in field:
        raise CodecError("INVALID_SCHEMA", "field %r is missing 'type'" % name)
    spec = parse_type(field["type"], depth)

    required = field.get("required", False)
    if not isinstance(required, bool):
        raise CodecError("INVALID_SCHEMA", "field %r 'required' must be a boolean" % name)

    has_default = "default" in field
    default = field.get("default")
    if has_default:
        try:
            check_value(spec, default)
        except CodecError as exc:
            raise CodecError(
                "INVALID_SCHEMA",
                "invalid default for field %r: %s" % (name, exc.message),
            )

    return {
        "id": fid,
        "name": name,
        "spec": spec,
        "required": required,
        "has_default": has_default,
        "default": default,
    }


def validate_schema(schema):
    """Validate the ordered field array of a struct schema."""
    if not isinstance(schema, list):
        raise CodecError("INVALID_SCHEMA", "schema must be an ordered array of field descriptors")
    return [validate_field(field) for field in schema]


def check_value(spec, value):
    """Recursively check that a value matches a type specification."""
    kind = spec["kind"]

    if kind == "bool":
        if not isinstance(value, bool):
            raise CodecError("INVALID_VALUE", "expected bool, got %s" % type(value).__name__)
        return

    if kind in BYTE_KINDS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CodecError("INVALID_VALUE", "expected byte, got %s" % type(value).__name__)
        if value < -128 or value > 127:
            raise CodecError("INTEGER_OVERFLOW", "byte value %d outside [-128, 127]" % value)
        return

    if kind in ZIGZAG_BITS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CodecError("INVALID_VALUE", "expected integer for %s, got %s" % (kind, type(value).__name__))
        bits = ZIGZAG_BITS[kind]
        low = -(1 << (bits - 1))
        high = (1 << (bits - 1)) - 1
        if value < low or value > high:
            raise CodecError(
                "INTEGER_OVERFLOW",
                "value %d outside %d-bit signed range" % (value, bits),
            )
        return

    if kind == "double":
        if isinstance(value, bool):
            raise CodecError("INVALID_VALUE", "expected double, got bool")
        if isinstance(value, (int, float)):
            return
        if isinstance(value, str) and value in _SPECIAL_FLOATS:
            return
        raise CodecError("INVALID_VALUE", "expected double number or NaN/Infinity string")

    if kind == "string":
        if not isinstance(value, str):
            raise CodecError("INVALID_VALUE", "expected string, got %s" % type(value).__name__)
        return

    if kind == "binary":
        parse_hex_value(value, "binary value")
        return

    if kind == "uuid":
        parse_uuid_value(value)
        return

    if kind in ("list", "set"):
        if not isinstance(value, (list, tuple)):
            raise CodecError("INVALID_VALUE", "expected array for %s" % kind)
        for item in value:
            check_value(spec["elem"], item)
        return

    if kind == "map":
        for key, val in map_pairs(value):
            check_value(spec["key"], key)
            check_value(spec["value"], val)
        return

    if kind == "struct":
        if not isinstance(value, dict):
            raise CodecError("INVALID_VALUE", "struct value must be an object")
        for field in spec["fields"]:
            if field["name"] in value:
                check_value(field["spec"], value[field["name"]])
        return

    raise CodecError("INVALID_SCHEMA", "unknown type kind %r" % kind)


def default_to_value(spec, value):
    """Convert a schema default (input representation) to a decoded value."""
    kind = spec["kind"]

    if kind == "double":
        if isinstance(value, str) and value in _SPECIAL_FLOATS:
            return _SPECIAL_FLOATS[value]
        return float(value)

    if kind in ZIGZAG_BITS or kind in BYTE_KINDS or kind == "bool" or kind == "string" or kind == "binary":
        return value

    if kind == "uuid":
        return str(_uuid.UUID(value))

    if kind in ("list", "set"):
        return [default_to_value(spec["elem"], item) for item in value]

    if kind == "map":
        return [
            [default_to_value(spec["key"], key), default_to_value(spec["value"], val)]
            for key, val in map_pairs(value)
        ]

    if kind == "struct":
        result = {}
        for field in spec["fields"]:
            if field["name"] in value:
                result[field["name"]] = default_to_value(field["spec"], value[field["name"]])
        return result

    return value


# ---------------------------------------------------------------------------
# Encoder
# ---------------------------------------------------------------------------

class Writer:
    """Byte sink with Compact varint / header helpers."""

    def __init__(self):
        self.buf = bytearray()
        self.depth = 0

    def append(self, byte):
        self.buf.append(byte & 0xFF)

    def bytes(self):
        return bytes(self.buf)

    def write_varint(self, number):
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            raise CodecError("INVALID_VALUE", "varint requires a non-negative integer")
        while number >= 0x80:
            self.buf.append((number & 0x7F) | 0x80)
            number >>= 7
        self.buf.append(number)

    def write_zigzag(self, number, bits):
        self.write_varint(zigzag_encode(number, bits))

    def write_field_header(self, fid, type_nibble, last_fid):
        """Write a field header using the short form when possible."""
        delta = fid - last_fid
        if 1 <= delta <= 15:
            self.buf.append(((delta & 0x0F) << 4) | (type_nibble & 0x0F))
        else:
            # Long form: high nibble zero, then the field id as a zig-zag
            # encoded i16 varint.
            self.buf.append(type_nibble & 0x0F)
            self.write_zigzag(fid, 16)


def encode_value(writer, spec, value):
    """Encode one value of the given (already validated) type spec."""
    kind = spec["kind"]

    if kind == "bool":
        if not isinstance(value, bool):
            raise CodecError(
                "INVALID_VALUE",
                "expected bool, got %s" % type(value).__name__,
            )
        # Boolean elements of collections/maps are payload bytes using the
        # compact boolean type ids (TRUE=1, FALSE=2).  Struct bool fields
        # never reach here: their value is carried by the field header.
        writer.append(CT_BOOL_TRUE if value else CT_BOOL_FALSE)
        return

    if kind in BYTE_KINDS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CodecError(
                "INVALID_VALUE",
                "expected byte, got %s" % type(value).__name__,
            )
        if value < -128 or value > 127:
            raise CodecError("INTEGER_OVERFLOW", "byte value %d outside [-128, 127]" % value)
        writer.append(value & 0xFF)
        return

    if kind in ZIGZAG_BITS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CodecError(
                "INVALID_VALUE",
                "expected integer for %s, got %s" % (kind, type(value).__name__),
            )
        writer.write_zigzag(value, ZIGZAG_BITS[kind])
        return

    if kind == "double":
        if isinstance(value, bool):
            raise CodecError("INVALID_VALUE", "expected double, got bool")
        if isinstance(value, str):
            if value not in _SPECIAL_FLOATS:
                raise CodecError("INVALID_VALUE", "unsupported double string %r" % value)
            number = _SPECIAL_FLOATS[value]
        elif isinstance(value, (int, float)):
            number = float(value)
        else:
            raise CodecError(
                "INVALID_VALUE",
                "expected double number, got %s" % type(value).__name__,
            )
        writer.buf.extend(struct.pack("<d", number))
        return

    if kind == "string":
        if not isinstance(value, str):
            raise CodecError("INVALID_VALUE", "expected string, got %s" % type(value).__name__)
        try:
            data = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CodecError("INVALID_VALUE", "string is not encodable as UTF-8: %s" % exc)
        writer.write_varint(len(data))
        writer.buf.extend(data)
        return

    if kind == "binary":
        data = parse_hex_value(value, "binary value")
        writer.write_varint(len(data))
        writer.buf.extend(data)
        return

    if kind == "uuid":
        data = parse_uuid_value(value)
        writer.write_varint(len(data))
        writer.buf.extend(data)
        return

    if kind in ("list", "set"):
        if not isinstance(value, (list, tuple)):
            raise CodecError("INVALID_VALUE", "expected array for %s" % kind)
        writer.depth += 1
        if writer.depth > MAX_NESTING:
            writer.depth -= 1
            raise CodecError("NESTING_LIMIT", "nesting depth exceeds %d" % MAX_NESTING)
        try:
            size = len(value)
            element_nibble = wire_nibble(spec["elem"])
            if size <= 14:
                writer.append((size << 4) | element_nibble)
            else:
                writer.append(0xF0 | element_nibble)
                writer.write_varint(size)
            for item in value:
                encode_value(writer, spec["elem"], item)
        finally:
            writer.depth -= 1
        return

    if kind == "map":
        pairs = map_pairs(value)
        writer.depth += 1
        if writer.depth > MAX_NESTING:
            writer.depth -= 1
            raise CodecError("NESTING_LIMIT", "nesting depth exceeds %d" % MAX_NESTING)
        try:
            size = len(pairs)
            writer.write_varint(size)
            if size:
                writer.append(
                    (wire_nibble(spec["key"]) << 4) | wire_nibble(spec["value"])
                )
            for key, val in pairs:
                encode_value(writer, spec["key"], key)
                encode_value(writer, spec["value"], val)
        finally:
            writer.depth -= 1
        return

    if kind == "struct":
        encode_struct(writer, spec["fields"], value)
        return

    raise CodecError("INVALID_SCHEMA", "unknown type kind %r" % kind)


def encode_struct(writer, fields, value):
    """Encode an ordered struct (its fields plus the STOP byte)."""
    if not isinstance(value, dict):
        raise CodecError("INVALID_VALUE", "struct value must be a JSON object")

    writer.depth += 1
    if writer.depth > MAX_NESTING:
        writer.depth -= 1
        raise CodecError("NESTING_LIMIT", "nesting depth exceeds %d" % MAX_NESTING)

    try:
        last_fid = 0
        for field in fields:
            name = field["name"]
            fid = field["id"]
            spec = field["spec"]

            if name in value:
                item = value[name]
            elif field["required"]:
                raise CodecError(
                    "MISSING_REQUIRED",
                    "required field %r (id %d) is missing from the value" % (name, fid),
                )
            else:
                # Absent optional fields are simply not serialised; defaults
                # are applied by the reading side.
                continue

            if spec["kind"] == "bool":
                if not isinstance(item, bool):
                    raise CodecError(
                        "INVALID_VALUE",
                        "field %r is bool but got %s" % (name, type(item).__name__),
                    )
                type_nibble = CT_BOOL_TRUE if item else CT_BOOL_FALSE
                writer.write_field_header(fid, type_nibble, last_fid)
                # The boolean value is the header nibble; no payload bytes.
            else:
                writer.write_field_header(fid, wire_nibble(spec), last_fid)
                encode_value(writer, spec, item)

            last_fid = fid

        writer.append(CT_STOP)
    finally:
        writer.depth -= 1


# ---------------------------------------------------------------------------
# Decoder
# ---------------------------------------------------------------------------

class Reader:
    """Byte cursor implementing Compact reading and unknown-field skipping."""

    def __init__(self, data, strict):
        self.data = data
        self.pos = 0
        # strict=True  (op=decode): unknown field ids are an UNKNOWN_FIELD
        # error.  strict=False (op=compat_decode): unknown fields are skipped
        # using their wire type so later fields remain reachable.
        self.strict = strict
        self.depth = 0

    # -- primitive readers --------------------------------------------------

    def read_u8(self):
        if self.pos >= len(self.data):
            raise CodecError(
                "TRUNCATED",
                "unexpected end of wire data at offset %d" % self.pos,
            )
        byte = self.data[self.pos]
        self.pos += 1
        return byte

    def read_varint(self):
        result = 0
        shift = 0
        for index in range(MAX_VARINT_BYTES):
            byte = self.read_u8()
            result |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                if index == MAX_VARINT_BYTES - 1 and (byte & 0x7F) > 1:
                    raise CodecError("INVALID_WIRE", "varint exceeds 64 bits")
                return result
            shift += 7
        raise CodecError("INVALID_WIRE", "varint is longer than %d bytes" % MAX_VARINT_BYTES)

    def read_exact(self, length):
        if length < 0 or self.pos + length > len(self.data):
            remaining = max(0, len(self.data) - self.pos)
            raise CodecError(
                "TRUNCATED",
                "need %d byte(s) at offset %d but only %d remain"
                % (length, self.pos, remaining),
            )
        chunk = self.data[self.pos:self.pos + length]
        self.pos += length
        return chunk

    def read_double(self):
        return struct.unpack("<d", self.read_exact(8))[0]

    def enter_composite(self):
        self.depth += 1
        if self.depth > MAX_NESTING:
            self.depth -= 1
            raise CodecError("NESTING_LIMIT", "nesting depth exceeds %d" % MAX_NESTING)

    # -- typed value reading ------------------------------------------------

    def check_element_type(self, spec, nibble):
        kind = spec["kind"]
        if kind == "bool":
            if nibble not in (CT_BOOL_TRUE, CT_BOOL_FALSE):
                raise CodecError(
                    "TYPE_MISMATCH",
                    "bool element expects type nibble 1/2 but got %d" % nibble,
                )
            return
        expected = wire_nibble(spec)
        if nibble != expected:
            raise CodecError(
                "TYPE_MISMATCH",
                "expected wire type %d (%s) but collection header has %d"
                % (expected, kind, nibble),
            )

    def read_element(self, spec, type_nibble):
        # Boolean collection elements are payload bytes (1=true, 2/0=false).
        if spec["kind"] == "bool":
            return self.read_u8() == CT_BOOL_TRUE
        return self.read_value(spec)

    def read_value(self, spec):
        kind = spec["kind"]

        if kind in BYTE_KINDS:
            raw = self.read_u8()
            return raw - 256 if raw >= 0x80 else raw

        if kind in ZIGZAG_BITS:
            unsigned = self.read_varint()
            value = zigzag_decode(unsigned)
            bits = ZIGZAG_BITS[kind]
            low = -(1 << (bits - 1))
            high = (1 << (bits - 1)) - 1
            if value < low or value > high:
                raise CodecError(
                    "INTEGER_OVERFLOW",
                    "decoded %d is outside the %s range [%d, %d]"
                    % (value, kind, low, high),
                )
            return value

        if kind == "double":
            return self.read_double()

        if kind in ("string", "binary", "uuid"):
            length = self.read_varint()
            raw = self.read_exact(length)
            if kind == "string":
                try:
                    return raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise CodecError("INVALID_UTF8", "string field is not valid UTF-8")
            if kind == "uuid":
                if len(raw) != 16:
                    raise CodecError(
                        "INVALID_WIRE",
                        "uuid value must be exactly 16 bytes, got %d" % len(raw),
                    )
                return str(_uuid.UUID(bytes=raw))
            return raw.hex()

        if kind in ("list", "set"):
            return self.read_collection(spec)

        if kind == "map":
            return self.read_map(spec)

        if kind == "struct":
            return self.read_struct(spec["fields"])

        raise CodecError("INVALID_SCHEMA", "unknown type kind %r" % kind)

    def read_collection(self, spec):
        self.enter_composite()
        try:
            header = self.read_u8()
            size_nibble = header >> 4
            element_nibble = header & 0x0F
            if size_nibble == 0x0F:
                size = self.read_varint()
            else:
                size = size_nibble

            element_spec = spec["elem"]
            self.check_element_type(element_spec, element_nibble)

            items = []
            for _ in range(size):
                items.append(self.read_element(element_spec, element_nibble))
            return items
        finally:
            self.depth -= 1

    def read_map(self, spec):
        self.enter_composite()
        try:
            size = self.read_varint()
            if size == 0:
                # An empty map is encoded as the single zero varint and has
                # no packed key/value type byte.
                return []

            type_byte = self.read_u8()
            key_nibble = type_byte >> 4
            value_nibble = type_byte & 0x0F
            self.check_element_type(spec["key"], key_nibble)
            self.check_element_type(spec["value"], value_nibble)

            pairs = []
            for _ in range(size):
                key = self.read_element(spec["key"], key_nibble)
                value = self.read_element(spec["value"], value_nibble)
                pairs.append([key, value])
            return pairs
        finally:
            self.depth -= 1

    def read_struct(self, fields):
        """Read one struct body up to and including its STOP byte."""
        self.enter_composite()
        try:
            by_id = {field["id"]: field for field in fields}
            found = {}
            seen = set()
            last_fid = 0

            while True:
                header = self.read_u8()
                if header == CT_STOP:
                    break

                delta_nibble = header >> 4
                type_nibble = header & 0x0F

                if delta_nibble == 0:
                    # Long form: explicit zig-zag encoded field id.
                    fid = zigzag_decode(self.read_varint())
                else:
                    fid = last_fid + delta_nibble
                last_fid = fid

                if type_nibble == CT_STOP:
                    raise CodecError(
                        "INVALID_WIRE",
                        "field header at offset %d uses the STOP type" % (self.pos - 1),
                    )

                field = by_id.get(fid)
                if field is None:
                    if self.strict:
                        raise CodecError(
                            "UNKNOWN_FIELD",
                            "field id %d is not defined by the reader schema" % fid,
                        )
                    # Compatibility mode: consume the unknown value according
                    # to its wire type so the following fields stay readable.
                    self.skip_value(type_nibble)
                    continue

                spec = field["spec"]
                name = field["name"]

                if spec["kind"] == "bool":
                    if type_nibble not in (CT_BOOL_TRUE, CT_BOOL_FALSE):
                        raise CodecError(
                            "TYPE_MISMATCH",
                            "field %r is bool but its header type nibble is %d"
                            % (name, type_nibble),
                        )
                    found[name] = type_nibble == CT_BOOL_TRUE
                else:
                    expected = wire_nibble(spec)
                    if type_nibble != expected:
                        raise CodecError(
                            "TYPE_MISMATCH",
                            "field %r (%s) expects compact type %d but header has %d"
                            % (name, spec["kind"], expected, type_nibble),
                        )
                    found[name] = self.read_value(spec)

                seen.add(fid)

            # Fill defaults and enforce required fields in schema order so
            # the returned object follows the reader-side definition.
            result = {}
            for field in fields:
                if field["id"] in seen:
                    result[field["name"]] = found[field["name"]]
                elif field["required"]:
                    raise CodecError(
                        "MISSING_REQUIRED",
                        "required field %r (id %d) is absent from the record"
                        % (field["name"], field["id"]),
                    )
                elif field["has_default"]:
                    result[field["name"]] = default_to_value(field["spec"], field["default"])
            return result
        finally:
            self.depth -= 1

    # -- generic skipping for unknown fields (compat_decode) ----------------

    def skip_value(self, type_nibble):
        if type_nibble in (CT_BOOL_TRUE, CT_BOOL_FALSE):
            # The boolean value is entirely carried by the header nibble.
            return
        if type_nibble == CT_BYTE:
            self.read_u8()
        elif type_nibble in (CT_I16, CT_I32, CT_I64):
            self.read_varint()
        elif type_nibble == CT_DOUBLE:
            self.read_exact(8)
        elif type_nibble == CT_BINARY:
            length = self.read_varint()
            self.read_exact(length)
        elif type_nibble in (CT_LIST, CT_SET):
            self.skip_collection()
        elif type_nibble == CT_MAP:
            self.skip_map()
        elif type_nibble == CT_STRUCT:
            self.skip_struct()
        else:
            raise CodecError(
                "INVALID_WIRE",
                "unknown compact type nibble %d at offset %d"
                % (type_nibble, self.pos - 1),
            )

    def skip_collection(self):
        self.enter_composite()
        try:
            header = self.read_u8()
            size_nibble = header >> 4
            element_nibble = header & 0x0F
            size = self.read_varint() if size_nibble == 0x0F else size_nibble
            for _ in range(size):
                self.skip_value(element_nibble)
        finally:
            self.depth -= 1

    def skip_map(self):
        self.enter_composite()
        try:
            size = self.read_varint()
            if size == 0:
                return
            type_byte = self.read_u8()
            key_nibble = type_byte >> 4
            value_nibble = type_byte & 0x0F
            for _ in range(size):
                self.skip_value(key_nibble)
                self.skip_value(value_nibble)
        finally:
            self.depth -= 1

    def skip_struct(self):
        self.enter_composite()
        try:
            while True:
                header = self.read_u8()
                if header == CT_STOP:
                    break
                delta_nibble = header >> 4
                type_nibble = header & 0x0F
                if delta_nibble == 0:
                    self.read_varint()  # long-form field id
                if type_nibble == CT_STOP:
                    raise CodecError("INVALID_WIRE", "invalid STOP type in field header")
                self.skip_value(type_nibble)
        finally:
            self.depth -= 1


def decode_record(schema, hex_text, strict):
    """Parse one bare struct record and reject any trailing bytes."""
    if not isinstance(hex_text, str):
        raise CodecError("INVALID_FIXTURE", "decode 'hex' must be a string")
    try:
        data = bytes.fromhex(hex_text)
    except ValueError:
        raise CodecError("INVALID_WIRE", "decode 'hex' is not valid hexadecimal")

    reader = Reader(data, strict=strict)
    value = reader.read_struct(schema)

    if reader.pos != len(data):
        raise CodecError(
            "TRAILING_BYTES",
            "%d byte(s) remain after the end of the complete record"
            % (len(data) - reader.pos),
        )
    return value


# ---------------------------------------------------------------------------
# Replay entry point
# ---------------------------------------------------------------------------

def replay(fixture):
    """Run one ``encode`` / ``decode`` / ``compat_decode`` fixture.

    Returns a report dict with either ``hex``/``value`` and ``error=None``
    or only ``error`` set to one of the documented error codes.  This
    function is guaranteed not to raise for fixture-driven input.
    """
    try:
        if not isinstance(fixture, dict):
            raise CodecError("INVALID_FIXTURE", "fixture must be a JSON object")

        operation = fixture.get("op")

        if operation == "encode":
            if "schema" not in fixture:
                raise CodecError("INVALID_FIXTURE", "encode fixture requires 'schema'")
            schema = validate_schema(fixture["schema"])
            if "value" not in fixture:
                raise CodecError("INVALID_FIXTURE", "encode fixture requires 'value'")
            value = fixture["value"]
            if not isinstance(value, dict):
                raise CodecError("INVALID_VALUE", "encode fixture requires a 'value' object")
            writer = Writer()
            encode_struct(writer, schema, value)
            return {"hex": writer.bytes().hex(), "error": None}

        if operation in ("decode", "compat_decode"):
            schema_key = "schema" if operation == "decode" else "reader_schema"
            if schema_key not in fixture:
                raise CodecError("INVALID_FIXTURE", "%s fixture requires '%s'" % (operation, schema_key))
            if "hex" not in fixture:
                raise CodecError("INVALID_FIXTURE", "%s fixture requires 'hex'" % operation)
            schema = validate_schema(fixture[schema_key])
            value = decode_record(
                schema,
                fixture["hex"],
                strict=(operation == "decode"),
            )
            return {"value": value, "error": None}

        raise CodecError("INVALID_FIXTURE", "unknown op %r" % (operation,))

    except CodecError as exc:
        return {"error": exc.code}
    except Exception:  # defensive replay contract: never leak a traceback
        return {"error": "INVALID_FIXTURE"}


# ---------------------------------------------------------------------------
# Backward-compatible functional helpers (the original stub exposed
# ``write(fields, value)`` / ``read(fields, data)``).  New code should use
# ``replay``; these wrappers keep direct codec callers working.
# ---------------------------------------------------------------------------

def write(fields, value):
    """Encode a struct value and return the Compact hex string."""
    schema = validate_schema(fields)
    writer = Writer()
    encode_struct(writer, schema, value)
    return writer.bytes().hex()


def read(fields, data, strict=True):
    """Decode a bare struct from bytes (or a hex string) into a dict.

    Raises :class:`CodecError` on any schema/wire/value problem.
    """
    schema = validate_schema(fields)
    if isinstance(data, str):
        data = bytes.fromhex(data)
    reader = Reader(data, strict=strict)
    result = reader.read_struct(schema)
    if reader.pos != len(data):
        raise CodecError(
            "TRAILING_BYTES",
            "%d byte(s) remain after the end of the complete record"
            % (len(data) - reader.pos),
        )
    return result
