"""Loki SDL Motion JPEG (SMJPEG) container demuxer and APCM IMA-ADPCM decoder.

The on-disk layout follows the SMJPEG ``smjpegdec`` specification:

* File header (16 bytes): ``\\x00\\nSMJPEG`` magic, big-endian uint32 version
  and big-endian uint32 duration in milliseconds.
* Variable-length header chunks ``_TXT`` / ``_VID`` / ``_SND`` made of a
  four-byte tag, a big-endian uint32 length and ``length`` payload bytes.
  Unknown header chunks (extension headers) are skipped by length. The header
  section is terminated by the bare four-byte ``HEND`` tag (no length field).
* Data chunks ``vidD`` / ``sndD`` made of a four-byte tag, a big-endian
  uint32 presentation timestamp in milliseconds and a big-endian uint32
  payload size.  The stream ends with the bare four-byte ``DONE`` tag.

``APCM`` audio is the QuickTime variant of IMA-ADPCM: every packet carries one
four-byte big-endian frame header per channel (signed 16-bit predictor,
``step_index`` and a reserved byte) followed by nibble pairs, the high nibble
of each byte being decoded first.
"""

import struct
import zlib

__all__ = ["SmjpegError", "parse", "MAX_COMMENT_BYTES"]


class SmjpegError(ValueError):
    """Raised when an SMJPEG stream is malformed or unsupported."""


SMJPEG_MAGIC = b"\x00\x0aSMJPEG"
FILE_HEADER_SIZE = 16

TAG_TEXT = b"_TXT"
TAG_VIDEO = b"_VID"
TAG_SOUND = b"_SND"
TAG_HEADER_END = b"HEND"
TAG_VIDEO_DATA = b"vidD"
TAG_SOUND_DATA = b"sndD"
TAG_DONE = b"DONE"

CODEC_VIDEO_JFIF = b"JFIF"
CODEC_AUDIO_APCM = b"APCM"
CODEC_AUDIO_PCM = b"NONE"

# Legacy C demuxers keep comment text in a fixed-size buffer; reject anything
# that cannot plausibly fit in one instead of buffering unbounded input.
MAX_COMMENT_BYTES = 256

# IMA-ADPCM quantisation step table (89 entries) and the index adjustment
# table, identical to FFmpeg's ADPCM_IMA_SMJPEG decoder.
IMA_ADPCM_STEP = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 659, 724, 796,
    875, 962, 1060, 1166, 1282, 1411, 1552, 1707, 1876, 2063,
    2270, 2496, 2746, 3019, 3322, 3654, 4019, 4420, 4862, 5349,
    5884, 6473, 7120, 7833, 8617, 9479, 10427, 11470, 12617, 13879,
    15267, 16794, 18474, 20323, 22353, 24589, 27046, 29753, 32767,
)
IMA_ADPCM_INDEX = (-1, -1, -1, -1, 2, 4, 6, 8,
                   -1, -1, -1, -1, 2, 4, 6, 8)
MAX_STEP_INDEX = len(IMA_ADPCM_STEP) - 1


def _decode_nibble(predictor, step_index, nibble):
    """Expand one 4-bit IMA-ADPCM nibble (QuickTime/FFmpeg SMJPEG variant)."""
    step = IMA_ADPCM_STEP[step_index]
    # Bit 3 is the sign, bits 0..2 are the magnitude.
    diff = step >> 3
    if nibble & 0x1:
        diff += step >> 2
    if nibble & 0x2:
        diff += step >> 1
    if nibble & 0x4:
        diff += step
    if nibble & 0x8:
        predictor -= diff
    else:
        predictor += diff
    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768
    step_index += IMA_ADPCM_INDEX[nibble]
    if step_index < 0:
        step_index = 0
    elif step_index > MAX_STEP_INDEX:
        step_index = MAX_STEP_INDEX
    return predictor, step_index


def _decode_apcm(payload, channels):
    """Decode one APCM packet into signed 16-bit PCM samples.

    Mono packets hold one 4-byte frame header; stereo packets hold two (left
    channel first).  Each following byte encodes two nibbles, high nibble
    first; for stereo the high nibble belongs to the left channel and the low
    nibble to the right channel, so decoded samples are already interleaved.
    """
    header_size = channels * 4
    if len(payload) < header_size:
        raise SmjpegError("truncated APCM packet: missing channel frame header")

    predictors = []
    step_indices = []
    for channel in range(channels):
        offset = channel * 4
        predictor, step_index, _reserved = struct.unpack_from(">hBB", payload, offset)
        if step_index > MAX_STEP_INDEX:
            raise SmjpegError(
                "invalid APCM step_index %d (must be 0..%d)"
                % (step_index, MAX_STEP_INDEX)
            )
        predictors.append(predictor)
        step_indices.append(step_index)

    body = payload[header_size:]
    pcm = []
    if channels == 1:
        predictor, step_index = predictors[0], step_indices[0]
        for byte in body:
            predictor, step_index = _decode_nibble(predictor, step_index, byte >> 4)
            pcm.append(predictor)
            predictor, step_index = _decode_nibble(predictor, step_index, byte & 0x0F)
            pcm.append(predictor)
        return pcm

    for byte in body:
        # High nibble first: left channel, then right channel.
        left, step_indices[0] = _decode_nibble(
            predictors[0], step_indices[0], byte >> 4
        )
        right, step_indices[1] = _decode_nibble(
            predictors[1], step_indices[1], byte & 0x0F
        )
        predictors[0], predictors[1] = left, right
        pcm.append(left)
        pcm.append(right)
    return pcm


def _video_stream(codec_tag):
    if codec_tag != CODEC_VIDEO_JFIF:
        raise SmjpegError("unknown video codec %r" % codec_tag)
    return {
        "kind": "video",
        "codec": "mjpeg",
        "width": 0,
        "height": 0,
        "declared_frames": 0,
        "packets": 0,
        "bytes": 0,
        "crc32": 0,
    }


def _audio_stream(codec_tag):
    if codec_tag == CODEC_AUDIO_APCM:
        codec = "adpcm_ima_smjpeg"
    elif codec_tag == CODEC_AUDIO_PCM:
        codec = "pcm_s16le"
    else:
        raise SmjpegError("unknown audio codec %r" % codec_tag)
    return {
        "kind": "audio",
        "codec": codec,
        "sample_rate": 0,
        "channels": 0,
        "packets": 0,
        "bytes": 0,
        "crc32": 0,
        "pcm16_crc32": 0,
    }


def parse(data: bytes) -> dict:
    """Demux an SMJPEG byte string and decode any APCM audio it contains."""
    if not isinstance(data, (bytes, bytearray)):
        raise SmjpegError("input must be bytes")
    buf = bytes(data)
    if len(buf) < FILE_HEADER_SIZE or buf[:8] != SMJPEG_MAGIC:
        raise SmjpegError("missing SMJPEG magic")

    version = struct.unpack_from(">I", buf, 8)[0]
    duration_ms = struct.unpack_from(">I", buf, 12)[0]

    position = FILE_HEADER_SIZE
    total_size = len(buf)

    comment = ""
    streams = []
    video_index = -1
    audio_index = -1
    # Per-stream scratch buffers, aligned with ``streams`` indices.
    payload_chunks = []
    pcm_chunks = []

    # ------------------------------------------------------------------ header
    header_ended = False
    while not header_ended:
        if position + 4 > total_size:
            raise SmjpegError("truncated header chunk: missing tag")
        tag = buf[position:position + 4]
        position += 4
        if tag == TAG_HEADER_END:
            header_ended = True
            break
        if position + 4 > total_size:
            raise SmjpegError("truncated header chunk %r: missing length" % tag)
        length = struct.unpack_from(">I", buf, position)[0]
        position += 4
        if length > total_size - position:
            raise SmjpegError("truncated header chunk %r: payload overruns file" % tag)
        body = buf[position:position + length]
        position += length

        if tag == TAG_TEXT:
            if length > MAX_COMMENT_BYTES:
                raise SmjpegError(
                    "_TXT comment too long: %d > %d bytes"
                    % (length, MAX_COMMENT_BYTES)
                )
            text = body
            if text.endswith(b"\x00"):
                text = text[:-1]
            try:
                comment = text.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SmjpegError("invalid UTF-8 in _TXT comment") from exc
        elif tag == TAG_VIDEO:
            if video_index >= 0:
                raise SmjpegError("duplicate _VID stream")
            if length < 12:
                raise SmjpegError("truncated _VID chunk")
            declared_frames, width, height = struct.unpack_from(">IHH", body, 0)
            stream = _video_stream(body[8:12])
            stream["width"] = width
            stream["height"] = height
            stream["declared_frames"] = declared_frames
            video_index = len(streams)
            streams.append(stream)
            payload_chunks.append([])
            pcm_chunks.append(None)
        elif tag == TAG_SOUND:
            if audio_index >= 0:
                raise SmjpegError("duplicate _SND stream")
            # Compact 8-byte header (uint16 rate) as used by Loki clips, plus
            # the original 12-byte layout (uint32 rate); extra extension bytes
            # are tolerated.
            if length == 8:
                sample_rate, bits, channels = struct.unpack_from(">HBB", body, 0)
                codec_tag = body[4:8]
            elif length >= 12:
                sample_rate, bits, channels = struct.unpack_from(">IBB", body, 0)
                codec_tag = body[6:10]
            else:
                raise SmjpegError("truncated _SND chunk")
            if channels not in (1, 2):
                raise SmjpegError("invalid audio channel count %d" % channels)
            if bits != 16:
                raise SmjpegError("unsupported audio bit depth %d" % bits)
            stream = _audio_stream(codec_tag)
            stream["sample_rate"] = sample_rate
            stream["channels"] = channels
            audio_index = len(streams)
            streams.append(stream)
            payload_chunks.append([])
            pcm_chunks.append([])
        # Any other tag is an extension header: skip it by declared length.

    if not streams:
        raise SmjpegError("missing stream declarations (_VID/_SND) before HEND")

    # -------------------------------------------------------------------- data
    packets = []
    while position < total_size:
        if position + 4 > total_size:
            raise SmjpegError("truncated data chunk: missing tag")
        tag = buf[position:position + 4]
        position += 4
        if tag == TAG_DONE:
            break
        if tag == TAG_VIDEO_DATA:
            stream_index = video_index
            kind = "video"
        elif tag == TAG_SOUND_DATA:
            stream_index = audio_index
            kind = "audio"
        else:
            raise SmjpegError("unknown data chunk %r" % tag)
        if stream_index < 0:
            raise SmjpegError("orphan %s packet: no matching stream header" % tag.decode())

        if position + 8 > total_size:
            raise SmjpegError("truncated data chunk %r: missing frame header" % tag)
        pts_ms, size = struct.unpack_from(">II", buf, position)
        position += 8
        if size > total_size - position:
            raise SmjpegError("truncated data chunk %r: payload overruns file" % tag)
        payload = buf[position:position + size]
        position += size

        stream = streams[stream_index]
        if kind == "audio":
            if stream["codec"] == "adpcm_ima_smjpeg":
                samples = _decode_apcm(payload, stream["channels"])
                pcm_chunks[stream_index].append(
                    b"".join(struct.pack("<h", sample) for sample in samples)
                )
            else:  # pcm_s16le
                if size % 2:
                    raise SmjpegError("truncated PCM packet: odd byte count")
                pcm_chunks[stream_index].append(payload)

        packets.append({
            "stream": stream_index,
            "pts_ms": pts_ms,
            "size": size,
            "crc32": zlib.crc32(payload),
        })
        stream["packets"] += 1
        stream["bytes"] += size
        payload_chunks[stream_index].append(payload)

    # --------------------------------------------------------------- finalise
    for index, stream in enumerate(streams):
        stream["crc32"] = zlib.crc32(b"".join(payload_chunks[index]))
        if stream["kind"] == "audio":
            stream["pcm16_crc32"] = zlib.crc32(b"".join(pcm_chunks[index]))

    return {
        "version": version,
        "duration": round(duration_ms / 1000.0, 6),
        "comment": comment,
        "frames": len(packets),
        "streams": streams,
        "packets": packets,
    }
