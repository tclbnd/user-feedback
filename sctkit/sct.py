"""Scitex CT (.sct) prepress continuous-tone image parser scaffold."""


class SctError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SctError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 2048:
        raise SctError("Scitex CT file shorter than 2048-byte header")

    comment = buf[:80].split(b"\x00", 1)[0].decode("latin-1").strip()
    if buf[80:82] != b"CT":
        raise SctError("invalid Scitex file type")

    return {
        "comment": comment,
        "units": "mm",
        "colorspace": "unknown",
        "separations": 0,
        "separations_mask": 0,
        "width": 0,
        "height": 0,
        "resolution_x": 0.0,
        "resolution_y": 0.0,
        "pixels": 0,
        "first_row": [],
        "picture_crc32": "00000000",
    }
