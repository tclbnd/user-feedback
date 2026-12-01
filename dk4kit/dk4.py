"""Duck Corp ADPCM_IMA_DK4 audio container parser and decoder."""
from __future__ import annotations

import struct
import zlib

ADPCM_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

IMA_INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)

DK4_MAGIC = b"DK4AUDIO"
CONTAINER_HEADER_SIZE = 16
CHANNEL_HEADER_SIZE = 4
MAX_STEP_INDEX = 88


class Dk4Error(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _expand_nibble(state: list[int], nibble: int) -> int:
    step = ADPCM_STEP_TABLE[state[1]]
    diff = step >> 3
    if nibble & 4:
        diff += step
    if nibble & 2:
        diff += step >> 1
    if nibble & 1:
        diff += step >> 2
    pred = state[0] - diff if (nibble & 8) else state[0] + diff
    state[0] = _clip_s16(pred)
    state[1] = max(0, min(88, state[1] + IMA_INDEX_TABLE[nibble]))
    return state[0]


def _read_channel_states(block: bytes, channels: int) -> tuple[list[list[int]], int]:
    """Parse the per-channel ``(int16 predictor, int16 step_index)`` headers.

    Each DK4 channel header is four bytes: a little-endian signed 16-bit
    initial predictor followed by a little-endian signed 16-bit IMA step
    index (valid range ``0..88``).  The predictor doubles as the block's
    first decoded PCM sample.
    """
    states: list[list[int]] = []
    off = 0
    for _ in range(channels):
        predictor = struct.unpack_from("<h", block, off)[0]
        step_index = struct.unpack_from("<h", block, off + 2)[0]
        if not 0 <= step_index <= MAX_STEP_INDEX:
            raise Dk4Error("step index out of range")
        states.append([predictor, step_index])
        off += CHANNEL_HEADER_SIZE
    return states, off


def _decode_block(block: bytes, channels: int, samples: list[int]) -> None:
    """Decode one raw ``ADPCM_IMA_DK4`` block into interleaved PCM.

    Layout follows FFmpeg ``AV_CODEC_ID_ADPCM_IMA_DK4``:

    * ``4 * channels`` header bytes (per-channel predictor + step index);
    * mono: every byte holds two nibbles for the single channel, low nibble
      first, high nibble second;
    * stereo: every byte holds one nibble per channel -- the low nibble is
      the left channel and the high nibble the right channel;
    * the header predictors are emitted as the block's first interleaved
      frame(s) so block boundaries never lose the anchor sample.
    """
    if len(block) < CHANNEL_HEADER_SIZE * channels:
        raise Dk4Error("block shorter than channel headers")

    states, payload_off = _read_channel_states(block, channels)

    # The stored predictors are the first PCM frame of this block.
    for state in states:
        samples.append(state[0])

    payload = block[payload_off:]
    if channels == 1:
        state = states[0]
        for byte in payload:
            samples.append(_expand_nibble(state, byte & 0x0F))
            samples.append(_expand_nibble(state, byte >> 4))
    else:
        left, right = states
        for byte in payload:
            samples.append(_expand_nibble(left, byte & 0x0F))
            samples.append(_expand_nibble(right, byte >> 4))


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Dk4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < CONTAINER_HEADER_SIZE or buf[: len(DK4_MAGIC)] != DK4_MAGIC:
        raise Dk4Error("invalid DK4AUDIO header")

    sample_rate, channels, flags, block_align, block_count = struct.unpack_from(
        "<HBBHH", buf, 8
    )
    if sample_rate == 0:
        raise Dk4Error("invalid sample rate")
    if channels not in (1, 2):
        raise Dk4Error("unsupported channel count")
    if flags != 0:
        raise Dk4Error("reserved header flags must be zero")
    if block_align != 0 and block_align < CHANNEL_HEADER_SIZE * channels:
        raise Dk4Error("invalid block_align")

    samples: list[int] = []
    pos = CONTAINER_HEADER_SIZE

    for _ in range(block_count):
        if pos + 4 > len(buf):
            raise Dk4Error("truncated block length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4

        if pkt_size > len(buf) - pos:
            raise Dk4Error("truncated block payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        if len(pkt) < CHANNEL_HEADER_SIZE * channels:
            raise Dk4Error("block shorter than channel headers")

        # block_align caps the number of block bytes fed to the decoder;
        # 0 means the whole declared packet is decoded.
        decode_len = len(pkt) if block_align == 0 else min(len(pkt), block_align)
        _decode_block(pkt[:decode_len], channels, samples)

    if pos != len(buf):
        raise Dk4Error("trailing bytes after final block")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "blocks": block_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
