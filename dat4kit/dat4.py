"""Eurocom ADPCM_IMA_DAT4 audio stream parser and decoder.

The container is the ``DAT4AUD0`` framing documented in README.md; the
payload block groups follow the native organization of FFmpeg's
``AV_CODEC_ID_ADPCM_IMA_DAT4`` decoder (``libavcodec/adpcm.c``) and the
32-byte-per-channel packet grouping of ``libavformat/musx.c``:

* A block group is ``32 * channels`` bytes and holds one independent
  ADPCM_IMA_DAT4 block per channel.
* Each channel block is ``int16`` little-endian predictor, ``uint16``
  little-endian step index and 28 packed IMA nibble bytes, decoding to
  56 signed 16-bit samples per channel (low nibble first in every byte).
* Samples of a block group are emitted frame-by-frame interleaved
  (frame 0: ch0, ch1, ...; frame 1: ...).
"""
import struct
import zlib


class Dat4Error(ValueError):
    pass


STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)

INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)

MAGIC = b"DAT4AUD0"
HEADER_SIZE = 16
CHANNEL_BLOCK_BYTES = 32
STATE_BYTES = 4
PAYLOAD_BYTES_PER_CHANNEL = CHANNEL_BLOCK_BYTES - STATE_BYTES  # 28
SAMPLES_PER_BLOCK = PAYLOAD_BYTES_PER_CHANNEL * 2             # 56
MAX_CHANNELS = 6
STEP_INDEX_LIMIT = len(STEP_TABLE) - 1                        # 88


def _expand(st: list, nibble: int) -> int:
    step = STEP_TABLE[st[1]]
    idx = max(0, min(STEP_INDEX_LIMIT, st[1] + INDEX_TABLE[nibble & 0x0F]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Dat4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise Dat4Error("invalid DAT4AUD0 header")

    sample_rate, channels, reserved, block_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise Dat4Error("invalid DAT4 sample rate")
    if not (1 <= channels <= MAX_CHANNELS):
        raise Dat4Error("invalid DAT4 channel count")
    if reserved != 0:
        raise Dat4Error("reserved header byte must be zero")

    group_size = CHANNEL_BLOCK_BYTES * channels
    expected_size = HEADER_SIZE + block_count * group_size
    if len(buf) < expected_size:
        raise Dat4Error("truncated DAT4 payload")
    if len(buf) > expected_size:
        raise Dat4Error("trailing bytes after DAT4 block groups")

    # Interleaved PCM output: out[frame * channels + channel].
    samples: list[int] = []
    pos = HEADER_SIZE
    for _ in range(block_count):
        channel_pcm: list[list[int]] = []
        for _ch in range(channels):
            # Native per-channel 32-byte DAT4 block: state header followed
            # by its own 28 nibble bytes (musx.c hands FFmpeg one such
            # 32*channels group per packet).
            predictor, step_index = struct.unpack_from("<hH", buf, pos)
            pos += STATE_BYTES
            state = [predictor, step_index % len(STEP_TABLE)]
            pcm: list[int] = []
            for offset in range(PAYLOAD_BYTES_PER_CHANNEL):
                byte = buf[pos + offset]
                pcm.append(_expand(state, byte & 0x0F))
                pcm.append(_expand(state, byte >> 4))
            pos += PAYLOAD_BYTES_PER_CHANNEL
            channel_pcm.append(pcm)

        for frame in range(SAMPLES_PER_BLOCK):
            for ch in range(channels):
                samples.append(channel_pcm[ch][frame])

    per_channel_samples = block_count * SAMPLES_PER_BLOCK
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "blocks": block_count,
        "samples": per_channel_samples,
        "duration": round(per_channel_samples / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
