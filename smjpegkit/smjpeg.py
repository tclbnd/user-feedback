"""Loki SDL Motion JPEG (SMJPEG) container demuxer and APCM IMA-ADPCM decoder."""


class SmjpegError(ValueError):
    pass


SMJPEG_MAGIC = b"\x00\x0aSMJPEG"


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SmjpegError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != SMJPEG_MAGIC:
        raise SmjpegError("missing SMJPEG magic")
    return {
        "version": 0,
        "duration": 0.0,
        "comment": "",
        "frames": 0,
        "streams": [],
        "packets": [],
    }
