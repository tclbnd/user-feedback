"""Simon & Schuster Interactive KVAG (.kvag) container and ADPCM_IMA_SSI decoder.

A ``.kvag`` file starts with a 14-byte little-endian header::

    offset  size  field
    0       4     magic, always ``b"KVAG"``
    4       4     uint32  data_size    ADPCM payload length in bytes
    8       4     uint32  sample_rate  sample rate in Hz
    12      2     uint16  channels     channel count minus one (0 = mono, 1 = stereo)

The payload that follows is raw ``ADPCM_IMA_SSI``: a plain IMA/DVI ADPCM stream
with no per-channel block headers.  Each byte holds two 4-bit nibbles that are
consumed high nibble first.  For stereo, bytes alternate channels (high nibble
= left, low nibble = right) and the decoder keeps one predictor and step index
per channel.  The starting predictor for every channel is zero and the starting
step index is zero; state carries on across the whole payload.

The tables and the ``diff = step/8 + step/4 + step/2 + step`` expansion match
FFmpeg's ``ADPCM_IMA_SSI`` decoder (``libavcodec/adpcm.c``), which sums the
shifted step values *before* adding them to the predictor, clamps the predictor
to the signed 16-bit range, and clamps the step index to ``[0, 88]``.
"""

import array
import struct
import sys
import zlib

HEADER_SIZE = 14
MAGIC = b"KVAG"
_FIRST_SAMPLES = 8

# Standard IMA/DVI ADPCM step table (89 entries).
_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024,
    3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493,
    10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767,
)

# Step index adjustment for the low three bits of a nibble (bit 3 is the sign).
_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8)

_MAX_STEP_INDEX = len(_STEP_TABLE) - 1


class KvagError(ValueError):
    pass


def _decode_nibble(nibble, predictor, step_index):
    """Advance one IMA nibble; return the new ``(predictor, step_index)``."""
    step = _STEP_TABLE[step_index]

    diff = step >> 3
    if nibble & 1:
        diff += step >> 2
    if nibble & 2:
        diff += step >> 1
    if nibble & 4:
        diff += step

    if nibble & 8:
        predictor -= diff
    else:
        predictor += diff
    predictor = max(-32768, min(32767, predictor))

    step_index += _INDEX_TABLE[nibble & 0x7]
    step_index = max(0, min(_MAX_STEP_INDEX, step_index))
    return predictor, step_index


def _decode(payload, channels):
    """Decode ``payload`` into interleaved signed 16-bit samples.

    Each byte carries two nibbles, high nibble first.  In mono the two nibbles
    are simply two consecutive samples.  In stereo the high nibble belongs to
    the left channel and the low nibble to the right, so the output is
    interleaved ``[L, R, L, R, ...]``.  Predictor and step-index state are kept
    per channel for the whole payload.
    """
    samples = []
    append = samples.append
    decode = _decode_nibble

    if channels == 1:
        predictor = 0
        step_index = 0
        for byte in payload:
            predictor, step_index = decode(byte >> 4, predictor, step_index)
            append(predictor)
            predictor, step_index = decode(byte & 0x0F, predictor, step_index)
            append(predictor)
        return samples

    left_predictor = 0
    left_index = 0
    right_predictor = 0
    right_index = 0
    for byte in payload:
        left_predictor, left_index = decode(byte >> 4, left_predictor, left_index)
        append(left_predictor)
        right_predictor, right_index = decode(byte & 0x0F, right_predictor, right_index)
        append(right_predictor)
    return samples


def _pack_pcm(samples):
    """Serialise interleaved samples as little-endian signed 16-bit PCM."""
    if not samples:
        return b""
    pcm = array.array("h", samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


def parse(data: bytes) -> dict:
    """Parse ``.kvag`` bytes and decode the ADPCM payload.

    Returns a dictionary with ``channels``, ``sample_rate``, ``data_size``,
    ``samples`` (per channel), ``duration``, ``peak``, ``first_samples`` and
    ``crc32``.  Raises :class:`KvagError` for a bad header, a non-positive
    sample rate or a payload shorter than the declared ``data_size``.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise KvagError("data must be bytes-like")
    data = bytes(data)

    if len(data) < HEADER_SIZE:
        raise KvagError("file too short for KVAG header")
    if data[:4] != MAGIC:
        raise KvagError("invalid KVAG magic")

    data_size, sample_rate, channels_minus_one = struct.unpack_from("<IIH", data, 4)

    if sample_rate == 0:
        raise KvagError("invalid sample rate: 0")
    if channels_minus_one not in (0, 1):
        raise KvagError(
            "unsupported channel count: %d" % (channels_minus_one + 1)
        )

    payload = data[HEADER_SIZE:]
    if len(payload) < data_size:
        raise KvagError(
            "truncated payload: declared %d bytes, found %d" % (data_size, len(payload))
        )
    payload = payload[:data_size]

    channels = channels_minus_one + 1
    samples = _decode(payload, channels)

    per_channel = len(samples) // channels
    duration = round(per_channel / sample_rate, 6) if per_channel else 0.0

    pcm = _pack_pcm(samples)
    crc = format(zlib.crc32(pcm) & 0xFFFFFFFF, "08x")

    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "data_size": data_size,
        "samples": per_channel,
        "duration": duration,
        "peak": max((abs(value) for value in samples), default=0),
        "first_samples": samples[:_FIRST_SAMPLES],
        "crc32": crc,
    }
