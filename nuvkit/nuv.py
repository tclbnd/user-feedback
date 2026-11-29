"""NuppelVideo and MythTV (``.nuv``) multimedia container demuxer.

A stream starts with a fixed 72-byte file header followed by a sequence of
self-describing frame records::

    0  : 2 bytes  record type, e.g. ``b"V1"``, ``b"A0"``, ``b"DR"``, ``b"R0"``
    2  : 2 bytes  record id / frame counter (informational)
    4  : int32 LE timecode in milliseconds (signed)
    8  : 3 bytes  payload length, little endian (24-bit)
    11 : 1 byte   flags

``R`` records (seek points) are header-only and carry no payload.  ``V1``
video records are keyframes while ``V2`` records are delta frames.  ``D``
records hold RTJpeg extradata payloads.  The MythTV variant additionally
carries an ``X`` record whose payload is an extended header describing the
actual video/audio codecs and audio parameters.
"""

import math
import struct
import zlib

NUPPEL_MAGIC = b"NuppelVideo\x00"
MYTH_MAGIC = b"MythTVVideo\x00"

HEADER_SIZE = 72
FRAME_HEADER_SIZE = 12

#: Record type bytes understood by the demuxer.
_KNOWN_TYPES = frozenset((b"V", b"A", b"D", b"R", b"X"))
#: Default codec/layout assumed for classic NuppelVideo streams.
_DEFAULT_VIDEO_FOURCC = "RJPG"
_DEFAULT_AUDIO_FOURCC = "RAWA"
_DEFAULT_SAMPLE_RATE = 44100
_DEFAULT_BITS_PER_SAMPLE = 16
_DEFAULT_CHANNELS = 2


class NuvError(ValueError):
    """Raised when a ``.nuv`` stream is malformed or truncated."""


def _hex_crc32(crc):
    return f"{crc & 0xFFFFFFFF:08x}"


def _fourcc(raw):
    """Decode a 4-byte codec tag, collapsing empty tags to ``""``."""
    if not any(raw):
        return ""
    return raw.rstrip(b"\x00").decode("ascii", errors="replace")


def _payload_length(buf, offset):
    """Read the 24-bit little-endian payload length at ``offset + 8``."""
    return buf[offset + 8] | (buf[offset + 9] << 8) | (buf[offset + 10] << 16)


def _parse_myth_ext(payload):
    """Decode the payload of a MythTV ``X`` (extended header) record."""
    if len(payload) < 20:
        raise NuvError("invalid MythTV extended header")
    (ext_version,) = struct.unpack_from("<I", payload, 0)
    video_fourcc = _fourcc(payload[4:8])
    audio_fourcc = _fourcc(payload[8:12])
    sample_rate, bits_per_sample, channels = struct.unpack_from("<3i", payload, 12)

    if sample_rate < 0 or bits_per_sample < 0 or channels < 0:
        raise NuvError("invalid MythTV audio metadata")

    audio_declared = bool(audio_fourcc) or bool(sample_rate) or bool(bits_per_sample) \
        or bool(channels)
    if audio_declared:
        if sample_rate <= 0 or bits_per_sample <= 0 or channels <= 0:
            raise NuvError("invalid MythTV audio metadata")
        if bits_per_sample % 8 or bits_per_sample > 64:
            raise NuvError("invalid MythTV audio metadata")
        if channels > 64:
            raise NuvError("invalid MythTV audio metadata")

    return {
        "ext_version": ext_version,
        "video_fourcc": video_fourcc,
        "audio_fourcc": audio_fourcc,
        "audio_declared": audio_declared,
        "sample_rate": sample_rate,
        "bits_per_sample": bits_per_sample,
        "channels": channels,
    }


def parse(data: bytes) -> dict:
    """Demux a NuppelVideo/MythTV ``.nuv`` stream.

    Raises :class:`NuvError` for invalid headers, negative frame rates,
    invalid MythTV audio metadata and truncated frames.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise NuvError("input must be bytes")
    buf = bytes(data)

    if len(buf) < HEADER_SIZE:
        raise NuvError("invalid NUV header")

    magic = buf[:12]
    if magic == MYTH_MAGIC:
        fmt = "mythtv"
    elif magic == NUPPEL_MAGIC:
        fmt = "nuppel"
    else:
        raise NuvError("invalid NUV header")

    version = buf[12:17].split(b"\x00", 1)[0].decode("ascii", errors="replace")
    width, height, _desired_w, _desired_h = struct.unpack_from("<4I", buf, 20)
    pimode = chr(buf[36])
    if pimode not in ("P", "I"):
        raise NuvError("invalid NUV header")

    aspect, fps = struct.unpack_from("<2d", buf, 40)
    if not math.isfinite(fps) or fps < 0:
        raise NuvError("invalid frame rate")
    if not math.isfinite(aspect):
        raise NuvError("invalid aspect ratio")

    video_frames = 0
    video_keyframes = 0
    audio_frames = 0
    seek_frames = 0
    extradata_bytes = 0
    video_timecodes = []
    video_crc = zlib.crc32(b"")
    audio_crc = zlib.crc32(b"")
    extradata_crc = zlib.crc32(b"")
    ext_header = None

    size = len(buf)
    offset = HEADER_SIZE
    while offset < size:
        if size - offset < FRAME_HEADER_SIZE:
            # A short tail is acceptable only as zero padding.
            if any(buf[offset:]):
                raise NuvError("truncated frame header")
            break

        record_type = buf[offset:offset + 2]
        major = record_type[:1]
        minor = record_type[1:2]

        if major not in _KNOWN_TYPES:
            if not any(buf[offset:]):
                # Zero padding at the tail of the file is harmless.
                break
            raise NuvError("invalid frame type")

        (timecode,) = struct.unpack_from("<i", buf, offset + 4)
        length = _payload_length(buf, offset)

        if major == b"R":
            # Seek-point records are header-only.
            seek_frames += 1
            offset += FRAME_HEADER_SIZE
            continue

        payload_end = offset + FRAME_HEADER_SIZE + length
        if payload_end > size:
            raise NuvError("truncated frame payload")
        payload = buf[offset + FRAME_HEADER_SIZE:payload_end]

        if major == b"V":
            video_frames += 1
            video_timecodes.append(timecode)
            if minor == b"1":
                video_keyframes += 1
            video_crc = zlib.crc32(payload, video_crc)
        elif major == b"A":
            audio_frames += 1
            audio_crc = zlib.crc32(payload, audio_crc)
        elif major == b"D":
            extradata_bytes += length
            extradata_crc = zlib.crc32(payload, extradata_crc)
        elif major == b"X":
            if ext_header is None:
                ext_header = _parse_myth_ext(payload)

        offset = payload_end

    # --- Resolve effective stream parameters ---------------------------------
    video_present = width > 0 or height > 0 or video_frames > 0

    if ext_header is not None and ext_header["video_fourcc"]:
        video_fourcc = ext_header["video_fourcc"]
    elif video_present:
        video_fourcc = _DEFAULT_VIDEO_FOURCC
    else:
        video_fourcc = ""

    audio_declared = ext_header is not None and ext_header["audio_declared"]
    audio_present = audio_declared or audio_frames > 0

    if audio_declared:
        audio_fourcc = ext_header["audio_fourcc"]
        sample_rate = ext_header["sample_rate"]
        bits_per_sample = ext_header["bits_per_sample"]
        channels = ext_header["channels"]
    elif audio_present:
        audio_fourcc = _DEFAULT_AUDIO_FOURCC
        sample_rate = _DEFAULT_SAMPLE_RATE
        bits_per_sample = _DEFAULT_BITS_PER_SAMPLE
        channels = _DEFAULT_CHANNELS
    else:
        audio_fourcc = ""
        sample_rate = 0
        bits_per_sample = 0
        channels = 0

    return {
        "format": fmt,
        "version": version,
        "pimode": pimode,
        "width": width,
        "height": height,
        "aspect": round(aspect, 6),
        "fps": round(fps, 6),
        "video_fourcc": video_fourcc,
        "audio_fourcc": audio_fourcc,
        "sample_rate": sample_rate,
        "bits_per_sample": bits_per_sample,
        "channels": channels,
        "frames": video_frames,
        "video_keyframes": video_keyframes,
        "audio_frames": audio_frames,
        "seek_frames": seek_frames,
        "extradata_bytes": extradata_bytes,
        "extradata_crc32": _hex_crc32(extradata_crc),
        "video_timecodes": video_timecodes,
        "video_crc32": _hex_crc32(video_crc),
        "audio_crc32": _hex_crc32(audio_crc),
    }
