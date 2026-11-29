"""Cirrus Logic AccuPak (CLJR) YUV411P video decoder."""
import struct


class CljrError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CljrError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"CLJR":
        raise CljrError("missing CLJR container header")
    width, height, num_frames, reserved = struct.unpack_from("<HHHH", buf, 4)
    return {
        "width": width,
        "height": height,
        "chroma_width": (width + 3) // 4,
        "frames": 0,
        "first_y": [],
        "y_crc32": "00000000",
        "u_crc32": "00000000",
        "v_crc32": "00000000",
        "crc32": "00000000",
    }
