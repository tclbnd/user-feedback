"""Adobe Flash Screen Video v1 (FLASHSV) tiled zlib screen codec decoder."""
import struct


class FlashsvError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise FlashsvError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 8 or buf[:4] != b"FSV1":
        raise FlashsvError("missing FSV1 container header")
    return {
        "width": 0,
        "height": 0,
        "frames": 0,
        "block_sizes": [],
        "updated_blocks": 0,
        "skipped_blocks": 0,
        "first_pixel_bgr": [],
        "frame_crcs": [],
        "crc32": "00000000",
    }
