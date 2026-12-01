"""Dahua DHAV (.dav) surveillance media stream demuxer.

The implementation mirrors the framing used by FFmpeg ``libavformat/dhav.c``:

* an optional 1024 byte ``DAHUA`` file header block;
* frames beginning with the ``DHAV`` sync word, a 24 byte fixed header, zero or
  more 4 byte extension sub-headers, the payload and an 8 byte ``dhav`` footer
  carrying the total frame length;
* resynchronisation by scanning for the next ``DHAV`` sync word whenever dirty
  bytes are encountered between frames.
"""
import struct
import zlib

DAHUA_MAGIC = b"DAHUA"
DAHUA_HEADER_SIZE = 0x400
SYNC = b"DHAV"
FOOTER_MAGIC = b"dhav"
HEADER_SIZE = 24
FOOTER_SIZE = 8
MIN_FRAME_LEN = HEADER_SIZE + FOOTER_SIZE

FRAME_KEY = 0xFD
FRAME_P = 0xFC
FRAME_AUDIO = 0xF0
FRAME_SKIP = 0xF1

EXT_GEOMETRY = 0x80
EXT_FRAME_RATE = 0x81
EXT_VIDEO_CODEC = 0x82
EXT_AUDIO = 0x83
EXT_SLOT_SIZE = 4

VIDEO_CODECS = ("mpeg4", "mjpeg", "h264", "hevc")
AUDIO_CODECS = (
    "pcm_s8",
    "pcm_s16le",
    "pcm_mulaw",
    "pcm_alaw",
    "aac",
    "mp2",
    "mp3",
    "adpcm_ms",
)


class DhavError(ValueError):
    """Raised when a DHAV stream is truncated or corrupt."""


def _crc(buf: bytes) -> str:
    return f"{zlib.crc32(buf) & 0xFFFFFFFF:08x}"


def _parse_extensions(buf, ext_start, ext_len):
    """Decode the fixed 4 byte extension sub-header slots.

    Every slot is laid out as ``[tag][sub][lo][hi]``; the trailing two bytes
    form a little endian 16 bit value.  Geometry slots use ``sub`` to select
    between byte sized (``sub == 0``) and 16 bit dimensions.
    """
    width = height = frame_rate = 0
    video_codec = audio_codec = ""
    audio_channels = sample_rate = 0
    if ext_len % EXT_SLOT_SIZE != 0:
        raise DhavError("malformed extension header length")
    for offset in range(ext_start, ext_start + ext_len, EXT_SLOT_SIZE):
        tag, sub, lo, hi = buf[offset:offset + EXT_SLOT_SIZE]
        value = lo | (hi << 8)
        if tag == EXT_GEOMETRY:
            if sub:
                # 16 bit geometry: width spans tag/sub, height is LE16.
                width = tag | (sub << 8)
                height = value
            else:
                # Compact byte sized geometry.
                width = lo
                height = hi
        elif tag == EXT_FRAME_RATE:
            frame_rate = hi
        elif tag == EXT_VIDEO_CODEC:
            if sub >= len(VIDEO_CODECS):
                raise DhavError(f"unknown video codec id {sub}")
            video_codec = VIDEO_CODECS[sub]
        elif tag == EXT_AUDIO:
            audio_channels = sub
            sample_rate = value
        # Unknown extension tags are forward compatible and ignored.
    return {
        "width": width,
        "height": height,
        "frame_rate": frame_rate,
        "video_codec": video_codec,
        "audio_channels": audio_channels,
        "sample_rate": sample_rate,
    }


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise DhavError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE:
        raise DhavError("truncated DHAV input")

    has_dahua = buf[:len(DAHUA_MAGIC)] == DAHUA_MAGIC
    pos = DAHUA_HEADER_SIZE if has_dahua else 0

    streams = []
    width = height = frame_rate = 0
    video_codec = audio_codec = ""
    audio_channels = sample_rate = 0

    frames = key_frames = p_frames = 0
    dropped_leading = skipped_f1 = audio_packets = 0
    resync_bytes = 0
    seen_keyframe = False
    processed_any = False

    video_pts, audio_pts = [], []
    video_buf, audio_buf = bytearray(), bytearray()

    while pos < len(buf):
        if buf[pos:pos + 4] != SYNC:
            nxt = buf.find(SYNC, pos + 1)
            if nxt == -1:
                # Trailing junk with no further frame: stop cleanly.
                break
            resync_bytes += nxt - pos
            pos = nxt
            continue

        if pos + HEADER_SIZE > len(buf):
            raise DhavError("truncated DHAV frame header")

        ftype = buf[pos + 4]
        audio_type = buf[pos + 5]
        frame_len = struct.unpack_from("<I", buf, pos + 12)[0]
        timestamp = struct.unpack_from("<I", buf, pos + 16)[0]
        ext_len = buf[pos + 22]

        if frame_len < MIN_FRAME_LEN or pos + frame_len > len(buf):
            raise DhavError("truncated or corrupt DHAV frame")
        if ext_len > frame_len - MIN_FRAME_LEN:
            raise DhavError("extension header exceeds frame bounds")

        ext = _parse_extensions(buf, pos + HEADER_SIZE, ext_len)
        width = width or ext["width"]
        height = height or ext["height"]
        frame_rate = frame_rate or ext["frame_rate"]
        if ext["video_codec"] and not video_codec:
            video_codec = ext["video_codec"]
        audio_channels = audio_channels or ext["audio_channels"]
        sample_rate = sample_rate or ext["sample_rate"]

        footer_start = pos + frame_len - FOOTER_SIZE
        if buf[footer_start:footer_start + 4] != FOOTER_MAGIC:
            raise DhavError("missing DHAV frame footer marker")
        footer_len = struct.unpack_from("<I", buf, footer_start + 4)[0]
        if footer_len != frame_len:
            raise DhavError("frame footer length mismatch")

        payload_start = pos + HEADER_SIZE + ext_len
        payload = buf[payload_start:footer_start]
        pts = timestamp * 1000
        processed_any = True

        if ftype == FRAME_KEY:
            seen_keyframe = True
            key_frames += 1
            frames += 1
            if "video" not in streams:
                streams.append("video")
            video_buf.extend(payload)
            video_pts.append(pts)
        elif ftype == FRAME_P:
            if not seen_keyframe:
                # Orphan predictive frame before the first keyframe.
                dropped_leading += 1
            else:
                p_frames += 1
                frames += 1
                if "video" not in streams:
                    streams.append("video")
                video_buf.extend(payload)
                video_pts.append(pts)
        elif ftype == FRAME_AUDIO:
            audio_packets += 1
            if "audio" not in streams:
                streams.append("audio")
            if audio_type >= len(AUDIO_CODECS):
                raise DhavError(f"unknown audio codec id {audio_type}")
            if not audio_codec:
                audio_codec = AUDIO_CODECS[audio_type]
            audio_buf.extend(payload)
            audio_pts.append(pts)
        elif ftype == FRAME_SKIP:
            # Auxiliary frame type explicitly marked as skippable.
            skipped_f1 += 1
        # Any other frame type is ignored without affecting the counters.

        pos += frame_len

    if not processed_any:
        raise DhavError("no valid DHAV frames found")

    return {
        "has_dahua_header": has_dahua,
        "streams": streams,
        "width": width,
        "height": height,
        "video_codec": video_codec,
        "frame_rate": frame_rate,
        "audio_codec": audio_codec,
        "audio_channels": audio_channels,
        "sample_rate": sample_rate,
        "frames": frames,
        "key_frames": key_frames,
        "p_frames": p_frames,
        "dropped_leading_p_frames": dropped_leading,
        "skipped_f1_frames": skipped_f1,
        "audio_packets": audio_packets,
        "resync_bytes": resync_bytes,
        "video_pts_list": video_pts,
        "audio_pts_list": audio_pts,
        "video_bytes": len(video_buf),
        "audio_bytes": len(audio_buf),
        "video_crc32": _crc(bytes(video_buf)),
        "audio_crc32": _crc(bytes(audio_buf)),
    }
