"""NuppelVideo and MythTV (.nuv) multimedia container demuxer (starter)."""
import struct
import zlib


class NuvError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise NuvError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 72 or buf[:12] not in (b"NuppelVideo\x00", b"MythTVVideo\x00"):
        raise NuvError("invalid NUV header")
    fmt = "mythtv" if buf[:6] == b"MythTV" else "nuppel"
    version = buf[12:17].split(b"\x00", 1)[0].decode("ascii", errors="replace")
    width, height, _dw, _dh = struct.unpack_from("<4I", buf, 20)
    pimode = chr(buf[36])
    aspect, fps = struct.unpack_from("<2d", buf, 40)
    # Baseline reads header only without frame demuxing or MythTV extended metadata.
    return {
        "format": fmt,
        "version": version,
        "pimode": pimode,
        "width": width,
        "height": height,
        "aspect": round(aspect, 6),
        "fps": round(fps, 6),
        "video_fourcc": "RJPG",
        "audio_fourcc": "RAWA",
        "sample_rate": 44100,
        "bits_per_sample": 16,
        "channels": 2,
        "frames": 0,
        "video_keyframes": 0,
        "audio_frames": 0,
        "seek_frames": 0,
        "extradata_bytes": 0,
        "extradata_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
        "video_timecodes": [],
        "video_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
        "audio_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
