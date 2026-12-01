"""Xilam DERF container parser and DERF_DPCM audio decoder.

Container layout follows FFmpeg ``libavformat/derf.c`` and the decoder
follows ``AV_CODEC_ID_DERF_DPCM`` from FFmpeg ``libavcodec/dpcm.c``:

* 12-byte little-endian header: magic ``b"DERF"``, ``u32 channels``
  (1 = mono, 2 = stereo), ``u32 data_size`` (payload byte count).
* Fixed sample rate of 22050 Hz.
* Each payload byte decodes to one signed 16-bit PCM sample.  Bit 7 is
  the sign (set = positive step, clear = negative step); the low 7 bits
  index a non-linear delta step table.  Indices beyond the linear base
  segment (>= 64) use the table's extended segments.
* The predictor state is kept per channel, saturated to signed 16-bit
  after every sample, and samples are emitted interleaved (L, R, ...).
"""
import struct
import zlib

DERF_SAMPLE_RATE = 22050
DERF_HEADER_SIZE = 12
DERF_MAGIC = b"DERF"

# Non-linear DERF delta step table (FFmpeg libavcodec/dpcm.c, DERF_DPCM).
# Indices 0..63 step linearly by 4; low-7-bit indices that exceed the
# base segment are handled by the extended segments at 64..95 and 96..127.
DERF_STEP_TABLE = (
    0x000, 0x004, 0x008, 0x00C, 0x010, 0x014, 0x018, 0x01C,
    0x020, 0x024, 0x028, 0x02C, 0x030, 0x034, 0x038, 0x03C,
    0x040, 0x044, 0x048, 0x04C, 0x050, 0x054, 0x058, 0x05C,
    0x060, 0x064, 0x068, 0x06C, 0x070, 0x074, 0x078, 0x07C,
    0x080, 0x084, 0x088, 0x08C, 0x090, 0x094, 0x098, 0x09C,
    0x0A0, 0x0A4, 0x0A8, 0x0AC, 0x0B0, 0x0B4, 0x0B8, 0x0BC,
    0x0C0, 0x0C4, 0x0C8, 0x0CC, 0x0D0, 0x0D4, 0x0D8, 0x0DC,
    0x0E0, 0x0E4, 0x0E8, 0x0EC, 0x0F0, 0x0F4, 0x0F8, 0x0FC,
    0x180, 0x184, 0x188, 0x18C, 0x190, 0x194, 0x198, 0x19C,
    0x1A0, 0x1A4, 0x1A8, 0x1AC, 0x1B0, 0x1B4, 0x1B8, 0x1BC,
    0x1C0, 0x1C4, 0x1C8, 0x1CC, 0x1D0, 0x1D4, 0x1D8, 0x1DC,
    0x1E0, 0x1E4, 0x1E8, 0x1EC, 0x1F0, 0x1F4, 0x1F8, 0x1FC,
    0x280, 0x284, 0x288, 0x28C, 0x290, 0x294, 0x298, 0x29C,
    0x2A0, 0x2A4, 0x2A8, 0x2AC, 0x2B0, 0x2B4, 0x2B8, 0x2BC,
    0x2C0, 0x2C4, 0x2C8, 0x2CC, 0x2D0, 0x2D4, 0x2D8, 0x2DC,
    0x2E0, 0x2E4, 0x2E8, 0x2EC, 0x2F0, 0x2F4, 0x2F8, 0x2FC,
)

_VALID_CHANNELS = (1, 2)


class DerfError(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _decode_dpcm(payload: bytes, channels: int) -> list:
    """Decode raw DERF_DPCM bytes to interleaved signed 16-bit samples."""
    states = [0] * channels
    samples = []
    append = samples.append
    table = DERF_STEP_TABLE
    ch = 0
    for byte in payload:
        delta = table[byte & 0x7F]
        if byte & 0x80:
            cur = states[ch] + delta
        else:
            cur = states[ch] - delta
        cur = _clip_s16(cur)
        states[ch] = cur
        append(cur)
        ch += 1
        if ch == channels:
            ch = 0
    return samples


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DerfError("input must be bytes")
    buf = bytes(data)
    if len(buf) < DERF_HEADER_SIZE:
        raise DerfError("truncated DERF header")
    if buf[:4] != DERF_MAGIC:
        raise DerfError("invalid DERF magic")

    channels, data_size = struct.unpack_from("<II", buf, 4)
    if channels not in _VALID_CHANNELS:
        raise DerfError(f"unsupported channel count: {channels}")
    if channels == 2 and data_size & 1:
        raise DerfError("odd payload size for stereo stream")

    payload_len = len(buf) - DERF_HEADER_SIZE
    if payload_len < data_size:
        raise DerfError(
            f"truncated payload: expected {data_size} bytes, got {payload_len}"
        )
    if payload_len > data_size:
        raise DerfError(
            f"trailing bytes after payload: expected {data_size} bytes, "
            f"got {payload_len}"
        )

    payload = buf[DERF_HEADER_SIZE:]
    samples = _decode_dpcm(payload, channels)

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": DERF_SAMPLE_RATE,
        "data_size": data_size,
        "samples": per_ch,
        "duration": round(per_ch / DERF_SAMPLE_RATE, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
