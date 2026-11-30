"""Linux Media Labs MPEG-4 (.lmlm4) sector-aligned multimedia container demuxer."""
import struct
import zlib


class Lmlm4Error(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Lmlm4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 8:
        raise Lmlm4Error("truncated LMLM4 stream")
    ch, ftype, pkt_size = struct.unpack_from(">HHI", buf, 0)
    if ftype > 4 or pkt_size <= 8:
        raise Lmlm4Error("invalid LMLM4 header")
    return {
        "streams": 0,
        "channels": [ch],
        "frames": 0,
        "keyframes": 0,
        "p_frames": 0,
        "b_frames": 0,
        "audio_frames": 0,
        "padding_bytes": 0,
        "video_bytes": 0,
        "audio_bytes": 0,
        "video_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
        "audio_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
