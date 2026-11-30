"""RAD Game Tools ADPCM_IMA_RAD audio stream parser and decoder.

The block decoder mirrors the ``AV_CODEC_ID_ADPCM_IMA_RAD`` path of FFmpeg
(``libavcodec/adpcm.c``): every block carries a 4-byte per-channel header
(signed ``int8`` step index, one padding byte, ``int16`` little-endian
predictor) followed by nibble-interleaved IMA ADPCM data.
"""
import struct
import zlib

MAGIC = b"RADADPCM"
HEADER_SIZE = 16
CHANNEL_HEADER_SIZE = 4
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
    """Decode one 4-bit nibble exactly like FFmpeg's RAD IMA expander."""
    predictor, index = state
    step = STEP_TABLE[index]
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    if nibble & 8:
        predictor -= diff
    else:
        predictor += diff
    predictor = max(-32768, min(32767, predictor))
    index += INDEX_TABLE[nibble & 0x0F]
    index = max(0, min(MAX_STEP_INDEX, index))
    state[0] = predictor
    state[1] = index
    return predictor


def _read_channel_header(buf: bytes, pos: int) -> list:
    """Read one 4-byte per-channel ADPCM_IMA_RAD header.

    Layout (matching FFmpeg ``adpcm_decode_frame``): the step index is a
    signed 8-bit value at offset 0, offset 1 is padding and the initial
    predictor is a signed 16-bit little-endian value at offset 2.
    Out-of-range indices are rejected instead of being silently clamped.
    """
    index = struct.unpack_from("<b", buf, pos)[0]
    if index < 0 or index > MAX_STEP_INDEX:
        raise RadAdpcmError("invalid ADPCM_IMA_RAD step index: %d" % index)
    predictor = struct.unpack_from("<h", buf, pos + 2)[0]
    return [predictor, index]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise RadAdpcmError("input must be bytes-like")
    buf = bytes(data)

    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise RadAdpcmError("invalid RADADPCM header")

    sample_rate, channels, reserved, block_align, block_count = \
        struct.unpack_from("<HBBHH", buf, 8)
    if sample_rate == 0:
        raise RadAdpcmError("sample rate must be non-zero")
    if channels not in (1, 2):
        raise RadAdpcmError("unsupported channel count: %d" % channels)
    if reserved != 0:
        raise RadAdpcmError("reserved header byte must be zero")

    header_bytes = CHANNEL_HEADER_SIZE * channels
    # FFmpeg requires body data after the per-channel headers; the RAD
    # container additionally demands that the body splits evenly across
    # channels so stereo nibble pairs always line up on byte boundaries.
    body_len = block_align - header_bytes
    if body_len <= 0 or body_len % channels != 0:
        raise RadAdpcmError("invalid block_align: %d" % block_align)

    expected_size = HEADER_SIZE + block_count * block_align
    if len(buf) != expected_size:
        raise RadAdpcmError(
            "truncated stream or trailing bytes: have %d, expected %d"
            % (len(buf), expected_size))

    samples = []
    pos = HEADER_SIZE

    for _ in range(block_count):
        states = [
            _read_channel_header(buf, pos + ch * CHANNEL_HEADER_SIZE)
            for ch in range(channels)
        ]
        pos += header_bytes

        body_end = pos + body_len
        body = buf[pos:body_end]
        pos = body_end

        if channels == 1:
            state = states[0]
            for byte in body:
                samples.append(_expand(state, byte >> 4))
                samples.append(_expand(state, byte & 0x0F))
        else:
            # FFmpeg interleaves stereo nibbles per byte: high nibble ->
            # left channel, low nibble -> right channel.
            left, right = states
            for byte in body:
                samples.append(_expand(left, byte >> 4))
                samples.append(_expand(right, byte & 0x0F))

    samples_per_channel = len(samples) // channels
    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "blocks": block_count,
        "samples": samples_per_channel,
        "duration": round(samples_per_channel / sample_rate, 6),
        "peak": max((abs(sample) for sample in samples), default=0),
        "first_samples": samples[:8],
        "crc32": "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
    }

