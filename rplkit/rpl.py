"""Escape / ARMovie RPL (.rpl) multimedia container demuxer.

An RPL file starts with a 21-line ASCII header.  The chunk payloads follow the
header and a textual chunk catalog lives at the decimal offset stored in header
line 17.  Header layout (0-based line numbers)::

    0   ``ARMovie`` signature
    1   title
    2   date
    3   author
    4   video format / version (124 = Escape 124, 130 = Escape 130, ...)
    5   width
    6   height
    7   video bits per pixel
    8   frames per second (may be fractional, e.g. ``29.97``)
    9   audio format (0 = no audio, 101 = Escape IMA ADPCM, ...)
    10  audio sample rate
    11  audio channels
    12  audio bits per sample (0 means 4-bit ADPCM)
    13  frames per chunk
    14  index of the *last* chunk (the real chunk count is one larger)
    15  reserved
    16  reserved
    17  chunk catalog offset (decimal)
    18-20 reserved

A chunk stores its video payload first and its audio payload directly after
it.  Catalog entries normally look like ``offset, video_size; audio_size``.
Chunks without a video keyframe (pure audio) omit the video part and are
written either as ``offset, audio_size`` or ``offset; audio_size``.

Escape 124 may pack several video frames into one chunk.  Every frame is
introduced by a ``flags`` field and a ``frame_size`` field (both 32-bit
little-endian); ``frame_size`` counts the complete frame record, including the
eight header bytes.
"""
import re
import struct
import zlib
from fractions import Fraction

__all__ = ["RplError", "parse"]

_CRC_MASK = 0xFFFFFFFF
#: Number of ASCII header lines preceding the payload and chunk catalog.
_HEADER_LINES = 21
#: Minimum number of header lines required to parse a file.
_MIN_HEADER_LINES = 18
#: Bit depth substituted for an audio bit-depth field of zero (4-bit ADPCM).
_ADPCM_BITS = 4

#: Audio format number -> codec, used when the header has no textual hint.
_AUDIO_FORMATS = {
    1: "pcm_s16le",
    2: "pcm_u8",
    3: "pcm_s8",
    4: "pcm_vidc",
    5: "adpcm_ima_acorn",
    101: "adpcm_ima_escape",
}

#: Trailing-text hints that select a specific audio codec.  RPL headers end
#: their audio lines with words such as ``escape`` or ``adpcm``; these hints
#: take precedence over the numeric audio format.
_AUDIO_HINTS = (
    ("escape", "adpcm_ima_escape"),
    ("acorn", "adpcm_ima_acorn"),
    ("vidc", "pcm_vidc"),
    ("pcm_s16le", "pcm_s16le"),
    ("s16", "pcm_s16le"),
    ("u8", "pcm_u8"),
    ("unsigned", "pcm_u8"),
    ("s8", "pcm_s8"),
    ("signed", "pcm_s8"),
)

_INT_RE = re.compile(r"-?\d+")


class RplError(ValueError):
    """Raised when an RPL container is malformed or unsupported."""


def _crc32(data):
    return "%08x" % (zlib.crc32(data) & _CRC_MASK)


def _split_header(data):
    """Return the first ``_HEADER_LINES`` header lines as latin1 strings.

    The header is split straight from the raw bytes so binary payload data is
    never decoded or scanned for line terminators.
    """
    lines = []
    start = 0
    for _ in range(_HEADER_LINES):
        end = data.find(b"\n", start)
        if end < 0:
            if start < len(data):
                lines.append(data[start:].decode("latin1"))
            break
        line = data[start:end]
        if line.endswith(b"\r"):
            line = line[:-1]
        lines.append(line.decode("latin1"))
        start = end + 1
    return lines


def _first_token(lines, index, name):
    if index >= len(lines):
        raise RplError("missing header field %r" % name)
    tokens = lines[index].split()
    if not tokens:
        raise RplError("empty header field %r" % name)
    return tokens[0]


def _int_field(lines, index, name):
    token = _first_token(lines, index, name)
    try:
        return int(token)
    except ValueError:
        raise RplError("invalid %s: %r" % (name, token))


def _fraction_field(lines, index, name):
    token = _first_token(lines, index, name)
    try:
        return Fraction(token)
    except (ValueError, ZeroDivisionError):
        raise RplError("invalid %s: %r" % (name, token))


def _audio_hint(lines):
    """Join the trailing text of the audio format and bit-depth header lines."""
    parts = []
    for index in (9, 12):
        if index < len(lines):
            tokens = lines[index].split()
            if len(tokens) > 1:
                parts.append(" ".join(tokens[1:]))
    return " ".join(parts).lower()


def _audio_codec(audio_format, audio_hint):
    """Classify the audio codec from the numeric format and textual hints.

    A zero audio format means the file has no audio track; a non-zero format
    is refined by the trailing text when one of the known words is present.
    """
    if not audio_format:
        return None
    for keyword, codec in _AUDIO_HINTS:
        if keyword in audio_hint:
            return codec
    if audio_format in _AUDIO_FORMATS:
        return _AUDIO_FORMATS[audio_format]
    raise RplError("unsupported audio format %d" % audio_format)


def _effective_audio_bits(codec, raw_bits):
    """Resolve the reported bit depth; a zero field always means 4-bit ADPCM."""
    return raw_bits if raw_bits > 0 else _ADPCM_BITS


def _parse_catalog_entry(line):
    """Parse a chunk catalog line into ``(offset, video_size, audio_size)``.

    Accepts ``offset, video_size; audio_size``, ``offset, audio_size`` (pure
    audio without a keyframe row) and ``offset; audio_size``.
    """
    if ";" in line:
        head, _, tail = line.partition(";")
        head_nums = [int(n) for n in _INT_RE.findall(head)]
        tail_nums = [int(n) for n in _INT_RE.findall(tail)]
        if not head_nums:
            raise RplError("invalid chunk catalog line: %r" % line)
        offset = head_nums[0]
        video_size = head_nums[1] if len(head_nums) > 1 else 0
        audio_size = tail_nums[0] if tail_nums else 0
        return offset, video_size, audio_size

    nums = [int(n) for n in _INT_RE.findall(line)]
    if not nums:
        raise RplError("invalid chunk catalog line: %r" % line)
    offset = nums[0]
    audio_size = nums[1] if len(nums) > 1 else 0
    return offset, 0, audio_size


def _split_escape124_frames(payload):
    """Split an Escape 124 video payload into ``(flags, frame_bytes)`` pairs."""
    frames = []
    pos = 0
    total = len(payload)
    while pos < total:
        if total - pos < 8:
            raise RplError("truncated Escape 124 frame header")
        flags, frame_size = struct.unpack_from("<II", payload, pos)
        if frame_size < 8 or pos + frame_size > total:
            raise RplError("invalid Escape 124 frame size %d" % frame_size)
        frames.append((flags, payload[pos + 8 : pos + frame_size]))
        pos += frame_size
    return frames


def parse(data: bytes) -> dict:
    """Demux an ARMovie RPL file into metadata, streams and packets."""
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"ARMovie"):
        raise RplError("bad RPL signature")
    data = bytes(data)

    lines = _split_header(data)
    if len(lines) < _MIN_HEADER_LINES:
        raise RplError("truncated RPL header")

    title = lines[1]
    video_format = _int_field(lines, 4, "video format")
    width = _int_field(lines, 5, "width")
    height = _int_field(lines, 6, "height")
    video_bpp = _int_field(lines, 7, "video bits per pixel")
    fps = _fraction_field(lines, 8, "frame rate")
    audio_format = _int_field(lines, 9, "audio format")
    sample_rate = _int_field(lines, 10, "audio sample rate")
    channels = _int_field(lines, 11, "audio channels")
    raw_audio_bits = _int_field(lines, 12, "audio bits per sample")
    frames_per_chunk = _int_field(lines, 13, "frames per chunk")
    last_chunk_index = _int_field(lines, 14, "last chunk index")
    catalog_offset = _int_field(lines, 17, "chunk catalog offset")

    # Header line 14 holds the index of the final chunk, so the real count is +1.
    chunk_count = last_chunk_index + 1
    if chunk_count <= 0:
        raise RplError("invalid chunk count %d" % chunk_count)
    if catalog_offset < 0 or catalog_offset > len(data):
        raise RplError("chunk catalog offset out of range")

    audio_codec = _audio_codec(audio_format, _audio_hint(lines))
    audio_bits = _effective_audio_bits(audio_codec, raw_audio_bits) if audio_codec else 0
    has_video = video_format != 0
    has_audio = audio_codec is not None

    catalog_lines = data[catalog_offset:].decode("latin1").splitlines()
    if len(catalog_lines) < chunk_count:
        raise RplError(
            "chunk catalog has %d entries, expected %d" % (len(catalog_lines), chunk_count)
        )

    packets = []
    video_payload = bytearray()
    audio_payload = bytearray()
    video_pts = 0
    audio_bit_pts = 0

    for chunk_index in range(chunk_count):
        offset, video_size, audio_size = _parse_catalog_entry(catalog_lines[chunk_index])
        if offset < 0 or video_size < 0 or audio_size < 0:
            raise RplError("negative chunk field at catalog entry %d" % chunk_index)
        end = offset + video_size + audio_size
        if end > len(data):
            raise RplError("chunk %d extends past end of file" % chunk_index)

        video_region = data[offset : offset + video_size]
        audio_region = data[offset + video_size : end]

        if has_video and video_size:
            if video_format == 124:
                for _flags, frame in _split_escape124_frames(video_region):
                    packets.append(
                        {
                            "stream": "video",
                            "chunk": chunk_index,
                            "pts": video_pts,
                            "size": len(frame),
                            "crc32": _crc32(frame),
                        }
                    )
                    video_payload.extend(frame)
                    video_pts += 1
            else:
                packets.append(
                    {
                        "stream": "video",
                        "chunk": chunk_index,
                        "pts": video_pts,
                        "size": len(video_region),
                        "crc32": _crc32(video_region),
                    }
                )
                video_payload.extend(video_region)
                video_pts += frames_per_chunk

        if has_audio and audio_size:
            packets.append(
                {
                    "stream": "audio",
                    "chunk": chunk_index,
                    "pts": audio_bit_pts,
                    "size": len(audio_region),
                    "crc32": _crc32(audio_region),
                }
            )
            audio_payload.extend(audio_region)
            audio_bit_pts += len(audio_region) * 8

    streams = []
    if has_video:
        streams.append(
            {
                "kind": "video",
                "codec": "video_%d" % video_format,
                "width": width,
                "height": height,
                "bpp": video_bpp,
                "fps": [fps.numerator, fps.denominator],
                "bytes": len(video_payload),
                "crc32": _crc32(video_payload),
            }
        )

    video_duration = 0.0
    if has_video and fps.numerator:
        video_duration = float(Fraction(video_pts) / fps)

    audio_duration = 0.0
    audio_bitrate = sample_rate * channels * audio_bits
    if has_audio:
        if sample_rate > 0 and channels > 0 and audio_bits > 0:
            audio_duration = audio_bit_pts / audio_bitrate
        streams.append(
            {
                "kind": "audio",
                "codec": audio_codec,
                "sample_rate": sample_rate,
                "channels": channels,
                "bpp": audio_bits,
                "bitrate": audio_bitrate,
                "bytes": len(audio_payload),
                "crc32": _crc32(audio_payload),
            }
        )

    return {
        "title": title,
        "chunks": chunk_count,
        "frames_per_chunk": frames_per_chunk,
        "frames": video_pts,
        "duration": round(max(video_duration, audio_duration), 6),
        "streams": streams,
        "packets": packets,
    }
