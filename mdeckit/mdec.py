"""Sony PlayStation MDEC (Motion Decoder) container parser scaffold."""
import struct


class MdecError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MdecError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:8] != b"PSXMDEC0":
        raise MdecError("invalid PSXMDEC0 container header")
    flags, frame_count = struct.unpack_from("<HH", buf, 8)
    if flags != 0 or frame_count == 0:
        raise MdecError("invalid PSXMDEC0 flags or frame_count")

    return {
        "frame_count": frame_count,
        "frames": [],
        "crc32": "00000000",
    }
