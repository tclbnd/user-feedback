"""Ubisoft Rayman 2 (.apm) container and ADPCM_IMA_APM audio decoder.

The container is a 100-byte little-endian header followed by the ADPCM
payload referenced by a trailing ``DATA`` marker::

    0x00  WORD   codec tag (always 0x2000, ADPCM_IMA_APM)
    0x02  WORD   channel count (1 or 2)
    0x04  DWORD  sample rate (Hz)
    0x08  DWORD  average bytes per second (informational)
    0x0C  WORD   block alignment (ADPCM bytes per channel block)
    0x0E  WORD   extension block size (0x50 / 80)
    0x10  DWORD  reserved / zero
    0x14  4cc    b"vs12"
    0x18  DWORD  declared total file size
    0x1C  DWORD  declared ADPCM payload byte length
    0x20  DWORD  reserved / zero (non-zero => saved-sample stream, unsupported)
    0x24  DWORD  reserved / zero
    0x28  DWORD  reserved / zero
    0x2C  int16  channel 0 initial predictor
    0x30  BYTE   channel 0 initial IMA step index
    0x38  int16  channel 1 initial predictor   (stereo only)
    0x3C  BYTE   channel 1 initial IMA step index (stereo only)
    0x60  4cc    b"DATA"
    0x64  ...    ADPCM_IMA_APM payload

Each payload byte holds one IMA-ADPCM nibble in its low four bits; the high
nibble is unused. Stereo payloads are block-interleaved: ``block_align``
left-channel bytes followed by ``block_align`` right-channel bytes.
"""
import struct
import zlib

CODEC_TAG = 0x2000
EXTENSION_SIZE = 0x50
HEADER_SIZE = 100
MAX_CHANNELS = 2
MAX_STEP_INDEX = 88

# Standard IMA-ADPCM quantization step table (89 entries, indices 0..88).
IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    875, 962, 1058, 1164, 1280, 1408, 1549, 1704, 1874, 2061,
    2267, 2493, 2742, 3016, 3317, 3649, 4014, 4415, 4857, 5342,
    5876, 6463, 7109, 7820, 8602, 9462, 10408, 11448, 12593, 13852,
    15237, 16761, 18435, 20278, 22305, 24535, 26987, 29683, 32767,
)

# IMA-ADPCM step-index adjustment table indexed by the 4-bit nibble.
IMA_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8,
                   -1, -1, -1, -1, 2, 4, 6, 8)


class ApmError(ValueError):
    """Raised when an APM container is malformed or unsupported."""


def _decode_nibble(predictor, step_index, code):
    """Expand one 4-bit IMA-ADPCM ``code`` (low nibble of a payload byte).

    Returns the new ``(predictor, step_index)`` pair; the predictor stays in
    signed 16-bit range and the step index is clamped to ``0..88``.
    """
    code &= 0x0F
    step = IMA_STEP_TABLE[step_index]
    diff = step >> 3
    if code & 0x1:
        diff += step >> 2
    if code & 0x2:
        diff += step >> 1
    if code & 0x4:
        diff += step
    if code & 0x8:
        diff = -diff
    predictor += diff
    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768
    step_index += IMA_INDEX_TABLE[code]
    if step_index < 0:
        step_index = 0
    elif step_index > MAX_STEP_INDEX:
        step_index = MAX_STEP_INDEX
    return predictor, step_index


def _decode_channel(predictor, step_index, blob):
    """Decode one contiguous channel block sequence to signed 16-bit PCM.

    Returns ``(pcm_samples, final_predictor, final_step_index)`` so callers
    processing multiple blocks can thread the running state forward.
    """
    pcm = [0] * len(blob)
    for pos, byte in enumerate(blob):
        predictor, step_index = _decode_nibble(predictor, step_index, byte)
        pcm[pos] = predictor
    return pcm, predictor, step_index


def parse(data: bytes) -> dict:
    """Parse an APM container and decode its ADPCM_IMA_APM payload.

    See the module docstring for the on-disk layout. The returned mapping
    follows the contract documented in ``README.md``.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise ApmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE:
        raise ApmError("truncated APM header")

    codec_tag = struct.unpack_from("<H", buf, 0x00)[0]
    channels = struct.unpack_from("<H", buf, 0x02)[0]
    sample_rate = struct.unpack_from("<I", buf, 0x04)[0]
    _avg_bytes_per_sec = struct.unpack_from("<I", buf, 0x08)[0]
    block_align = struct.unpack_from("<H", buf, 0x0C)[0]
    extension_size = struct.unpack_from("<H", buf, 0x0E)[0]
    _reserved = struct.unpack_from("<I", buf, 0x10)[0]
    if codec_tag != CODEC_TAG:
        raise ApmError("invalid APM header: bad codec tag 0x%04x" % codec_tag)
    if channels not in (1, MAX_CHANNELS):
        raise ApmError("invalid APM header: unsupported channel count %d" % channels)
    if extension_size != EXTENSION_SIZE:
        raise ApmError("invalid APM header: bad extension size %d" % extension_size)
    if block_align == 0:
        raise ApmError("invalid APM header: block alignment must be non-zero")

    if buf[0x14:0x18] != b"vs12":
        raise ApmError("missing vs12 marker")
    if buf[0x60:0x64] != b"DATA":
        raise ApmError("missing DATA marker")

    _file_size, data_size = struct.unpack_from("<II", buf, 0x18)

    # The three reserved dwords between data_size and the seed predictor must
    # be zero; a non-zero value denotes a saved-sample stream this decoder
    # does not support.
    saved_flags = struct.unpack_from("<III", buf, 0x20)
    if any(saved_flags):
        raise ApmError("unsupported saved-sample stream")

    # Per-channel decoder seed state (12-byte stride from 0x2C).
    channel_state = []
    for channel in range(channels):
        predictor = struct.unpack_from("<i", buf, 0x2C + 12 * channel)[0]
        if predictor > 32767:
            predictor = 32767
        elif predictor < -32768:
            predictor = -32768
        step_index = buf[0x30 + 12 * channel]
        if step_index > MAX_STEP_INDEX:
            step_index = MAX_STEP_INDEX
        channel_state.append((predictor, step_index))

    payload = buf[HEADER_SIZE:]
    if len(payload) < data_size:
        raise ApmError("truncated ADPCM payload: expected %d bytes, got %d"
                       % (data_size, len(payload)))
    payload = payload[:data_size]

    frame_size = channels * block_align
    if data_size % frame_size != 0:
        if channels == MAX_CHANNELS:
            raise ApmError("misaligned stereo payload: %d bytes is not a "
                           "multiple of %d" % (data_size, frame_size))
        raise ApmError("misaligned ADPCM payload: %d bytes is not a multiple "
                       "of block alignment %d" % (data_size, block_align))

    if channels == 1:
        mono, _, _ = _decode_channel(*channel_state[0], payload)
        decoded = [mono]
    else:
        frame_count = data_size // frame_size
        left = []
        right = []
        left_predictor, left_index = channel_state[0]
        right_predictor, right_index = channel_state[1]
        for frame in range(frame_count):
            offset = frame * frame_size
            left_block, left_predictor, left_index = _decode_channel(
                left_predictor, left_index, payload[offset:offset + block_align])
            left.extend(left_block)
            right_offset = offset + block_align
            right_block, right_predictor, right_index = _decode_channel(
                right_predictor, right_index,
                payload[right_offset:right_offset + block_align])
            right.extend(right_block)
        decoded = [left, right]

    samples_per_channel = len(decoded[0])
    interleaved = [
        sample
        for frame in zip(*decoded)
        for sample in frame
    ]

    peak = max((abs(sample) for sample in interleaved), default=0)
    pcm = struct.pack("<%dh" % len(interleaved), *interleaved) if interleaved else b""
    crc32 = zlib.crc32(pcm) & 0xFFFFFFFF

    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "data_size": data_size,
        "samples": samples_per_channel,
        "peak": peak,
        "first_samples": interleaved[:8],
        "crc32": "%08x" % crc32,
    }
