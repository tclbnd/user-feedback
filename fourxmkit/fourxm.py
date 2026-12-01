"""4X Technologies (.4xm) RIFF multimedia container demuxer (starter)."""
import struct
import zlib


class FourxmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise FourxmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 24 or buf[0:4] != b"RIFF" or buf[8:12] != b"4XMV":
        raise FourxmError("invalid 4XM RIFF header")
    if buf[12:16] != b"LIST" or buf[20:24] != b"HEAD":
        raise FourxmError("missing LIST-HEAD")
    # Baseline only verifies RIFF/4XMV framing without parsing HEAD tracks or MOVI packets.
    return {
        "width": 0,
        "height": 0,
        "video_version": 0,
        "fps": 1.0,
        "frames": 0,
        "video_pts_list": [],
        "video_tag_counts": {},
        "video_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
        "audio_tracks": [],
    }
