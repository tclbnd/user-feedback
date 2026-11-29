"""DICOM (.dcm) medical image decoder."""
import zlib

PREAMBLE_SIZE = 128


class DcmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < PREAMBLE_SIZE + 4:
        raise DcmError("truncated DICOM file")
    data = bytes(data)
    if data[PREAMBLE_SIZE : PREAMBLE_SIZE + 4] != b"DICM":
        raise DcmError("missing DICM prefix")
    # Placeholder parser
    return {
        "width": 0,
        "height": 0,
        "transfer_syntax": "",
        "photometric": "",
        "bits_allocated": 0,
        "bits_stored": 0,
        "signed": False,
        "sequences": 0,
        "pixels": 0,
        "first_row": [],
        "picture_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
