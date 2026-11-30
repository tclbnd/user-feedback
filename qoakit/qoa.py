"""Quite OK Audio (.qoa) container parser and full 4-tap LMS decoder.

Implements the QOA specification:

* ``qoaf`` file header holding the total number of samples per channel.
* One or more frames carrying an 8-byte frame header, per-channel LMS
  predictor state (4 history + 4 weight ``int16`` values) and 64-bit
  slices of 20 quantised residuals each.
* Residual dequantisation through the 16x8 QOA scale-factor table,
  reconstruction with the 4-tap LMS predictor and signed-16-bit clamping.
* Multi-frame consistency checks (constant channel count / sample rate,
  exact frame sizes, matching sample totals, no trailing bytes).

Decoded audio is returned as interleaved signed 16-bit PCM summaries.
"""
import struct
import zlib


class QoaError(ValueError):
    pass


QOA_MAGIC = b"qoaf"
QOA_MAX_CHANNELS = 8
QOA_SLICE_LEN = 20
QOA_FRAME_MAX_SAMPLES = 5120
_INT16_MIN = -32768
_INT16_MAX = 32767

# QOA dequantisation table: 16 scale factors x 8 residual indices.
DEQUANT = (
    (1, -1, 3, -3, 5, -5, 7, -7),
    (5, -5, 18, -18, 32, -32, 49, -49),
    (16, -16, 53, -53, 95, -95, 145, -145),
    (34, -34, 113, -113, 203, -203, 315, -315),
    (63, -63, 210, -210, 378, -378, 588, -588),
    (104, -104, 345, -345, 621, -621, 967, -967),
    (158, -158, 528, -528, 950, -950, 1479, -1479),
    (228, -228, 760, -760, 1368, -1368, 2131, -2131),
    (316, -316, 1053, -1053, 1895, -1895, 2951, -2951),
    (422, -422, 1405, -1405, 2529, -2529, 3940, -3940),
    (548, -548, 1828, -1828, 3290, -3290, 5127, -5127),
    (696, -696, 2320, -2320, 4175, -4175, 6507, -6507),
    (868, -868, 2893, -2893, 5207, -5207, 8115, -8115),
    (1064, -1064, 3548, -3548, 6386, -6386, 9952, -9952),
    (1286, -1286, 4288, -4288, 7718, -7718, 12030, -12030),
    (1536, -1536, 5120, -5120, 9216, -9216, 14336, -14336),
)

# Backwards-compatible alias: scale factor 0 maps to the raw residuals.
RAW_RESIDUAL = DEQUANT[0]


def _clamp_int16(value: int) -> int:
    if value > _INT16_MAX:
        return _INT16_MAX
    if value < _INT16_MIN:
        return _INT16_MIN
    return value


def _lms_predict(history, weights) -> int:
    """Sum of element-wise history*weight products, arithmetic shift 13."""
    prediction = (
        history[0] * weights[0]
        + history[1] * weights[1]
        + history[2] * weights[2]
        + history[3] * weights[3]
    ) >> 13
    return _clamp_int16(prediction)


def _lms_update(history, weights, sample: int) -> None:
    """Adapt the LMS weights and rotate the history window."""
    delta = sample >> 4
    for i in range(4):
        adjustment = -delta if history[i] < 0 else delta
        weights[i] = _clamp_int16(weights[i] + adjustment)
    history[0] = history[1]
    history[1] = history[2]
    history[2] = history[3]
    history[3] = sample


def _decode_frame(buf: bytes, pos: int):
    """Decode one QOA frame starting at ``pos``.

    Returns ``(channels, sample_rate, frame_samples, frame_size, pcm)``
    where ``pcm`` is the interleaved signed-16 sample list for the frame.
    """
    if pos + 8 > len(buf):
        raise QoaError("truncated QOA frame header")

    header = struct.unpack_from(">Q", buf, pos)[0]
    channels = (header >> 56) & 0xFF
    sample_rate = (header >> 32) & 0xFFFFFF
    frame_samples = (header >> 16) & 0xFFFF
    frame_size = header & 0xFFFF

    if not 1 <= channels <= QOA_MAX_CHANNELS:
        raise QoaError("invalid QOA frame header: channel count out of range")
    if sample_rate == 0:
        raise QoaError("invalid QOA frame header: sample rate must be positive")
    if not 1 <= frame_samples <= QOA_FRAME_MAX_SAMPLES:
        raise QoaError("invalid QOA frame header: frame samples out of range")
    if frame_size == 0:
        raise QoaError("invalid QOA frame header: frame size must be positive")

    num_slices = (frame_samples + QOA_SLICE_LEN - 1) // QOA_SLICE_LEN
    expected_size = 8 + 16 * channels + 8 * num_slices * channels
    if frame_size != expected_size:
        raise QoaError(
            f"invalid QOA frame size: header declares {frame_size}, "
            f"frame requires {expected_size}"
        )
    if pos + frame_size > len(buf):
        raise QoaError("truncated QOA frame payload")

    # Per-channel LMS state: 4 int16 history samples + 4 int16 weights.
    lms_states = []
    lms_base = pos + 8
    for channel in range(channels):
        offset = lms_base + channel * 16
        history = list(struct.unpack_from(">4h", buf, offset))
        weights = list(struct.unpack_from(">4h", buf, offset + 8))
        lms_states.append((history, weights))

    pcm = [0] * (frame_samples * channels)
    slice_pos = lms_base + 16 * channels
    for group in range(num_slices):
        group_base = group * QOA_SLICE_LEN
        for channel in range(channels):
            word = struct.unpack_from(">Q", buf, slice_pos)[0]
            slice_pos += 8
            history, weights = lms_states[channel]
            scale_factor = word >> 60
            table = DEQUANT[scale_factor]
            for j in range(QOA_SLICE_LEN):
                residual_index = (word >> (57 - 3 * j)) & 0x7
                residual = table[residual_index]
                sample = _clamp_int16(
                    _lms_predict(history, weights) + residual
                )
                _lms_update(history, weights, sample)
                sample_index = group_base + j
                if sample_index < frame_samples:
                    pcm[sample_index * channels + channel] = sample

    return channels, sample_rate, frame_samples, frame_size, pcm


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise QoaError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 8 or buf[:4] != QOA_MAGIC:
        raise QoaError("invalid QOA file header")

    total_samples = struct.unpack_from(">I", buf, 4)[0]
    if total_samples == 0:
        raise QoaError("QOA total_samples must be positive")

    pos = 8
    channels = None
    sample_rate = None
    frame_count = 0
    decoded_per_channel = 0
    pcm_samples = []
    peak = 0

    while pos < len(buf):
        (
            frame_channels,
            frame_rate,
            frame_samples,
            frame_size,
            frame_pcm,
        ) = _decode_frame(buf, pos)

        if channels is None:
            channels = frame_channels
            sample_rate = frame_rate
        elif frame_channels != channels:
            raise QoaError(
                f"channel count changed between frames: expected {channels}, "
                f"got {frame_channels}"
            )
        elif frame_rate != sample_rate:
            raise QoaError(
                f"sample rate changed between frames: expected {sample_rate}, "
                f"got {frame_rate}"
            )

        pcm_samples.extend(frame_pcm)
        frame_peak = max((abs(s) for s in frame_pcm), default=0)
        if frame_peak > peak:
            peak = frame_peak
        decoded_per_channel += frame_samples
        pos += frame_size
        frame_count += 1

    if frame_count == 0:
        raise QoaError("QOA stream contains no frames")
    if pos != len(buf):
        raise QoaError("trailing bytes after final QOA frame")
    if decoded_per_channel != total_samples:
        raise QoaError(
            f"total_samples mismatch: header declares {total_samples}, "
            f"frames decode {decoded_per_channel}"
        )

    pcm = struct.pack(f"<{len(pcm_samples)}h", *pcm_samples)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "frames": frame_count,
        "samples": decoded_per_channel,
        "duration": round(decoded_per_channel / sample_rate, 6),
        "peak": peak,
        "first_samples": pcm_samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
