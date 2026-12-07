"""Offline replay of compact gateway frames."""

from struct import pack


class FixtureError(ValueError):
    pass


def encode(value):
    if value is None:
        return b"N"
    if type(value) is bool:
        return b"T" if value else b"F"
    if type(value) is int:
        if -16 <= value < 48:
            return bytes([0x90 + value])
        if -(1 << 31) <= value < 1 << 31:
            return b"I" + pack(">i", value)
    if type(value) is float:
        return b"\x5b" if value == 0 else b"D" + pack(">d", value)
    if isinstance(value, str):
        body = value.encode("utf-8")
        if len(body) < 32:
            return bytes([len(body)]) + body
    raise FixtureError("INVALID_VALUE")


def decode(data):
    if not data:
        raise FixtureError("TRUNCATED")
    tag = data[0]
    if tag in b"NTF":
        return {78: None, 84: True, 70: False}[tag]
    if 0x80 <= tag <= 0xBF:
        return tag - 0x90
    if tag <= 31:
        try:
            return data[1:1 + tag].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FixtureError("INVALID_UTF8") from exc
    raise FixtureError("UNKNOWN_TAG")


def solve(fixture):
    if not isinstance(fixture, dict):
        raise FixtureError("INVALID_FIXTURE")
    op = fixture.get("op")
    if op == "encode" and "value" in fixture:
        try:
            return {"hex": encode(fixture["value"]).hex()}
        except UnicodeEncodeError as exc:
            raise FixtureError("INVALID_UTF8") from exc
    if op in ("decode", "inspect") and isinstance(fixture.get("hex"), str):
        try:
            data = bytes.fromhex(fixture["hex"])
        except ValueError as exc:
            raise FixtureError("INVALID_FIXTURE") from exc
        value = decode(data)
        return {"value": value} if op == "decode" else {
            "value": value, "bytes": len(data), "ref_count": 0, "class_count": 0, "type_count": 0}
    raise FixtureError("INVALID_FIXTURE")
