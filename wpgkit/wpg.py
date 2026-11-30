"""WordPerfect Graphics (WPG1) bitmap and RLE decoder."""
import zlib
from .tables import DEFAULT_WPG_PALETTE

MAGIC = b"\xffWPC"


class WpgError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
        raise WpgError("truncated WPG header")
    if bytes(data[:4]) != MAGIC:
        raise WpgError("bad WPG magic")
    # Placeholder implementation
    return {
        "width": 0,
        "height": 0,
        "bpp": 0,
        "record_type": 0,
        "records": 0,
        "pixels": 0,
        "first_row": [],
        "picture_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
