"""Khoros VIFF (.xv) scientific image decoder."""
import zlib

HEADER_SIZE = 1024
VFF_IDENT = 0xAB


class ViffError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_SIZE:
        raise ViffError("truncated VIFF header")
    data = bytes(data)
    if data[0] != VFF_IDENT:
        raise ViffError("bad VIFF identifier")
    # Placeholder implementation
    return {
        "width": 0,
        "height": 0,
        "endian": "BE",
        "bands": 0,
        "storage_type": 0,
        "has_colormap": False,
        "pixels": 0,
        "first_row": [],
        "picture_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
