"""RAD Game Tools ADPCM_IMA_RAD audio stream parser and decoder."""
import struct
import zlib

MAGIC = b"RADADPCM"
HEADER_SIZE = 16
MAX_STEP_INDEX = 88


class RadAdpcmError(ValueError):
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


def _expand(state: list, nibble: int) -> int:
    """Advance one channel's (predictor, step_index) state by one nibble.

    Mirrors FFmpeg's ``adpcm_ima_expand_nibble``: the step size is taken from
    the *current* index, the index is then advanced, and the predictor is
    clamped to the signed 16-bit range.
    """
    step = STEP_TABLE[state[1]]
    diff = ((2 * (nibble & 0x07) + 1) * step) >> 3
    predictor = state[0] - diff if nibble & 0x08 else state[0] + diff
    state[0] = max(-32768, min(32767, predictor))
    state[1] = max(0, min(MAX_STEP_INDEX, state[1] + INDEX_TABLE[nibble & 0x0F]))
    return state[0]


def _decode_block(buf: bytes, pos: int, channels: int, block_align: int) -> list:
    """Decode one ADPCM_IMA_RAD block into interleaved signed 16-bit samples.

    Each block starts with a ``(u16 step_index, s16 predictor)`` pair per
    channel, followed by the ADPCM nibbles. The nibble bytes are interleaved
    per byte: byte ``i`` belongs to channel ``i % channels``, and within a byte
    the low nibble is decoded before the high nibble (FFmpeg interleaves four
    bytes per channel per group, which is equivalent to per-byte rotation).
    """
    states = []
    for ch in range(channels):
        step_index, predictor = struct.unpack_from("<Hh", buf, pos + 4 * ch)
        if step_index > MAX_STEP_INDEX:
            raise RadAdpcmError(
                "invalid step index %d in channel %d" % (step_index, ch)
            )
        states.append([predictor, step_index])

    body_start = pos + 4 * channels
    body = buf[body_start : pos + block_align]

    per_channel = [[] for _ in range(channels)]
    for i, byte in enumerate(body):
        state = states[i % channels]
        out = per_channel[i % channels]
        out.append(_expand(state, byte & 0x0F))
        out.append(_expand(state, byte >> 4))

    count = len(per_channel[0]) if per_channel else 0
    interleaved = []
    for i in range(count):
        for ch in range(channels):
            interleaved.append(per_channel[ch][i])
    return interleaved


def parse(data: bytes) -> dict:
    """Parse a ``.rad`` container and decode its ``ADPCM_IMA_RAD`` blocks."""
    if not isinstance(data, (bytes, bytearray)):
        raise RadAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise RadAdpcmError("invalid RADADPCM header")

    sample_rate, channels, reserved, block_align, block_count = struct.unpack_from(
        "<HBBHH", buf, 8
    )
    if sample_rate == 0:
        raise RadAdpcmError("invalid sample rate")
    if channels not in (1, 2):
        raise RadAdpcmError("unsupported channel count %d" % channels)
    if reserved != 0:
        raise RadAdpcmError("invalid reserved byte %d" % reserved)

    header_bytes = 4 * channels
    if block_align <= header_bytes:
        raise RadAdpcmError("invalid block_align %d" % block_align)
    if (block_align - header_bytes) % channels != 0:
        raise RadAdpcmError(
            "block_align %d is not a multiple of the %d-byte header"
            % (block_align, header_bytes)
        )

    expected = HEADER_SIZE + block_count * block_align
    if expected > len(buf):
        raise RadAdpcmError("truncated block data")
    if expected < len(buf):
        raise RadAdpcmError("trailing bytes after %d blocks" % block_count)

    samples = []
    pos = HEADER_SIZE
    for _ in range(block_count):
        samples.extend(_decode_block(buf, pos, channels, block_align))
        pos += block_align

    per_ch = len(samples) // channels
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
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
