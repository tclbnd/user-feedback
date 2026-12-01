"""Dahua DHAV (.dav) surveillance media stream demuxer."""
import struct
import zlib


class DhavError(ValueError):
    pass


def _crc(buf: bytes) -> str:
    return f"{zlib.crc32(buf) & 0xFFFFFFFF:08x}"


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise DhavError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 24:
        raise DhavError("truncated DHAV input")

    has_dahua = buf[0:5] == b"DAHUA"
    pos = 0x400 if has_dahua else 0
    if pos >= len(buf) or buf[pos : pos + 4] != b"DHAV":
        raise DhavError("missing DHAV frame sync")

    frames = key_frames = p_frames = audio_packets = 0
    video_buf, audio_buf = bytearray(), bytearray()
    streams = []

    while pos + 24 <= len(buf) and buf[pos : pos + 4] == b"DHAV":
        ftype = buf[pos + 4]
        frame_len = struct.unpack_from("<I", buf, pos + 12)[0]
        if frame_len < 32 or pos + frame_len > len(buf):
            break
        ext_len = buf[pos + 22]
        payload = buf[pos + 24 + ext_len : pos + frame_len - 8]
        if ftype in (0xFD, 0xFC):
            if "video" not in streams:
                streams.append("video")
            video_buf.extend(payload)
            frames += 1
            if ftype == 0xFD:
                key_frames += 1
            else:
                p_frames += 1
        elif ftype == 0xF0:
            if "audio" not in streams:
                streams.append("audio")
            audio_buf.extend(payload)
            audio_packets += 1
        pos += frame_len

    return {
        "has_dahua_header": has_dahua,
        "streams": streams,
        "width": 0,
        "height": 0,
        "video_codec": "",
        "frame_rate": 0,
        "audio_codec": "",
        "audio_channels": 0,
        "sample_rate": 0,
        "frames": frames,
        "key_frames": key_frames,
        "p_frames": p_frames,
        "dropped_leading_p_frames": 0,
        "skipped_f1_frames": 0,
        "audio_packets": audio_packets,
        "resync_bytes": 0,
        "video_pts_list": [],
        "audio_pts_list": [],
        "video_bytes": len(video_buf),
        "audio_bytes": len(audio_buf),
        "video_crc32": _crc(bytes(video_buf)),
        "audio_crc32": _crc(bytes(audio_buf)),
    }
