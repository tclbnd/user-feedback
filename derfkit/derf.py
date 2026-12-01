"""Xilam DERF (``.adp``) container parser and ``DERF_DPCM`` audio decoder.

The container layout and the decoding rules follow FFmpeg's
``libavformat/derf.c`` and the ``AV_CODEC_ID_DERF_DPCM`` case in
``libavcodec/dpcm.c``:

* 12-byte little-endian header: ``b"DERF"``, ``u32 channels`` (1 or 2),
  ``u32 data_size`` (payload byte count immediately following the header);
* the fixed sample rate is 22050 Hz;
* every payload byte is one DERF_DPCM sample: bit 7 is the sign bit and the
  low 7 bits are an index into the 96-entry non-linear step table; indices
  above the table are clamped to the last entry (32767);
* each channel keeps its own signed 16-bit predictor, updated with
  saturation (``av_clip_int16`` semantics);
* mono yields one sample per byte; stereo bytes alternate L/R with two
  independent predictor states and the output is frame-interleaved
  ``[L0, R0, L1, R1, ...]``.

The parser additionally enforces the stricter contract of ``README.md``:
unsupported channel counts, odd stereo payload lengths, truncated payloads
and trailing bytes all raise :class:`DerfError`.
"""

import struct
import zlib

DERF_MAGIC = b"DERF"
DERF_HEADER_SIZE = 12
DERF_SAMPLE_RATE = 22050

#: Non-linear DERF_DPCM differential step table (96 entries).
#:
#: The low-7-bit byte index is clamped to ``len(table) - 1`` before lookup,
#: so indices 96..127 resolve to the final step (32767), matching the native
#: decoder's ``csel`` clamp against ``0x5f``.
DERF_STEP_TABLE = (
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14,
    16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60,
    66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253,
    279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024,
    3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493,
    10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767,
)

_DERF_TABLE_LAST_INDEX = len(DERF_STEP_TABLE) - 1  # 95
_S16_MIN = -32768
_S16_MAX = 32767


class DerfError(ValueError):
    """Raised when a DERF container or payload violates the contract."""


def _clip_s16(value: int) -> int:
    """Clip an integer to the signed 16-bit range (``av_clip_int16``)."""
    if value > _S16_MAX:
        return _S16_MAX
    if value < _S16_MIN:
        return _S16_MIN
    return value


def decode_derf_dpcm(payload: bytes, channels: int) -> list[int]:
    """Decode raw DERF_DPCM payload bytes into interleaved signed samples.

    ``channels`` must be ``1`` or ``2``.  The returned list has exactly
    ``len(payload)`` entries (one decoded sample per payload byte); for
    stereo the entries alternate between the two isolated channel states.
    """
    if channels not in (1, 2):
        raise DerfError("unsupported channel count: %r" % (channels,))

    table = DERF_STEP_TABLE
    last_index = _DERF_TABLE_LAST_INDEX
    state_left = 0
    state_right = 0
    samples: list[int] = []
    append = samples.append

    for index, byte in enumerate(payload):
        step_index = byte & 0x7F
        if step_index > last_index:
            # Out-of-range low-7-bit indices (96..127) clamp to the last
            # table entry, exactly as the native decoder does.
            step_index = last_index

        step = table[step_index]
        if byte & 0x80:
            # Bit 7 is the sign branch: set means a negative delta.
            step = -step

        if channels == 2 and (index & 1):
            state_right = _clip_s16(state_right + step)
            sample = state_right
        else:
            state_left = _clip_s16(state_left + step)
            sample = state_left

        append(sample)

    return samples


def parse(data: bytes) -> dict:
    """Parse and decode a complete ``DERF`` ``.adp`` file.

    Returns the summary dictionary documented in ``README.md``.  Raises
    :class:`DerfError` for any malformed or truncated container.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise DerfError("input must be bytes")
    buf = bytes(data)

    if len(buf) < DERF_HEADER_SIZE or buf[:4] != DERF_MAGIC:
        raise DerfError("invalid DERF header: missing DERF magic or short header")

    channels, data_size = struct.unpack_from("<II", buf, 4)

    if channels not in (1, 2):
        raise DerfError("unsupported DERF channel count: %d (expected 1 or 2)"
                        % channels)

    if channels == 2 and (data_size & 1):
        raise DerfError("stereo DERF payload length must be even, got %d bytes"
                        % data_size)

    payload_end = DERF_HEADER_SIZE + data_size
    if len(buf) < payload_end:
        raise DerfError("truncated DERF payload: declared %d bytes but file "
                        "only contains %d payload bytes"
                        % (data_size, len(buf) - DERF_HEADER_SIZE))
    if len(buf) > payload_end:
        raise DerfError("trailing bytes after DERF payload: %d unexpected byte(s)"
                        % (len(buf) - payload_end))

    payload = buf[DERF_HEADER_SIZE:payload_end]
    samples = decode_derf_dpcm(payload, channels)

    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    per_channel = data_size // channels

    return {
        "channels": channels,
        "sample_rate": DERF_SAMPLE_RATE,
        "data_size": data_size,
        "samples": per_channel,
        "duration": round(per_channel / DERF_SAMPLE_RATE, 6),
        "peak": max((abs(sample) for sample in samples), default=0),
        "first_samples": samples[:8],
        "crc32": "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
    }

