"""Adobe Flash SWF ADPCM (``AV_CODEC_ID_ADPCM_SWF``) container parser and decoder.

The raw bitstream is the Adobe Flash SWF ADPCM payload documented in the SWF
File Format Specification and decoded by FFmpeg's ``adpcm_swf`` codec:

* a single 2-bit code-width selector (``bits = value + 2`` -> 2/3/4/5-bit);
* one or more blocks, each beginning with a per-channel state header
  (16-bit signed initial predictor + 6-bit step-index table position);
* up to 4095 interleaved delta frames per block, each frame holding one
  variable-width code per channel, MSB-first;
* state is kept independently per channel and reset from the header of every
  new block; the last block is naturally truncated when the bits run out.

The ADPCM expansion is the generic IMA scheme used by FFmpeg: the top bit of
every code is the sign and the remaining magnitude bits accumulate the IMA
weights ``step/8, step/4, step/2, step, 2*step, ...`` according to the code
width, with width-specific step-index tables.
"""
import struct
import zlib


class SwfAdpcmError(ValueError):
    pass


# IMA-ADPCM quantization step table (89 entries, valid indices 0..88).
STEP_TABLE = (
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

# Per-width step-index adjustment tables (FFmpeg adpcm_data).
# Indexed by the magnitude bits (code with the sign bit masked off), so each
# table holds 2**(code_bits - 1) entries.
INDEX_TABLE = {
    2: (-1, 2),
    3: (-1, -1, 1, 2),
    4: (-1, -1, -1, -1, 2, 4, 6, 8),
    5: (-1, -1, -1, -1, -1, -1, -1, -1,
        1, 2, 4, 8, 16, 32, 64, 0),
}

# A block carries an initial sample per channel plus at most 4095 delta frames.
MAX_DELTA_FRAMES = 4095

# Per-channel state header: 16-bit signed predictor + 6-bit step index.
STATE_HEADER_BITS = 22

CONTAINER_HEADER_SIZE = 16
MAGIC = b"SWFADPCM"


class _BitReader:
    """MSB-first bit reader over the raw SWF ADPCM bitstream."""

    def __init__(self, data: bytes):
        self.data = data
        self.total = len(data) * 8
        self.pos = 0

    def left(self) -> int:
        return self.total - self.pos

    def read_bits(self, n: int) -> int:
        if n < 0 or self.pos + n > self.total:
            raise SwfAdpcmError("truncated ADPCM bitstream")
        val = 0
        for _ in range(n):
            b = self.data[self.pos >> 3]
            bit = (b >> (7 - (self.pos & 7))) & 1
            val = (val << 1) | bit
            self.pos += 1
        return val

    def read_sbits(self, n: int) -> int:
        val = self.read_bits(n)
        if val & (1 << (n - 1)):
            val -= 1 << n
        return val


def _expand_code(code: int, code_bits: int, predictor: int,
                 step_index: int):
    """Decode one variable-width IMA ADPCM code (FFmpeg adpcm_swf scheme).

    Returns the new ``(predictor, step_index)`` pair.
    """
    step = STEP_TABLE[step_index]
    # Base magnitude step/8 plus one IMA weight per magnitude bit, starting
    # at step/8 for the lowest magnitude bit and doubling toward the sign.
    diff = step >> 3
    magnitude = code & ((1 << (code_bits - 1)) - 1)
    weight = step >> 3
    while magnitude:
        if magnitude & 1:
            diff += weight
        magnitude >>= 1
        weight <<= 1
    if code & (1 << (code_bits - 1)):
        predictor -= diff
    else:
        predictor += diff
    predictor = max(-32768, min(32767, predictor))
    step_index += INDEX_TABLE[code_bits][code & ((1 << (code_bits - 1)) - 1)]
    step_index = max(0, min(88, step_index))
    return predictor, step_index


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SwfAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < CONTAINER_HEADER_SIZE or buf[:8] != MAGIC:
        raise SwfAdpcmError("invalid SWFADPCM header")

    sample_rate, channels, flags, payload_size = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise SwfAdpcmError("invalid sample rate: must be greater than 0")
    if channels not in (1, 2):
        raise SwfAdpcmError("invalid channel count: must be 1 or 2")
    if flags != 0:
        raise SwfAdpcmError("invalid flags: reserved field must be 0")
    if payload_size != len(buf) - CONTAINER_HEADER_SIZE:
        raise SwfAdpcmError(
            "payload size mismatch: header declares %d bytes, stream has %d"
            % (payload_size, len(buf) - CONTAINER_HEADER_SIZE)
        )
    if payload_size < 3:
        raise SwfAdpcmError("truncated payload: no code-width selector")

    payload = buf[CONTAINER_HEADER_SIZE:CONTAINER_HEADER_SIZE + payload_size]
    br = _BitReader(payload)

    # The whole stream shares one 2-bit code-width selector.
    code_bits = br.read_bits(2) + 2
    frame_bits = code_bits * channels

    samples: list[int] = []
    blocks = 0

    while True:
        # A new block needs a full per-channel state header.  Anything left
        # over after the final block is natural byte-alignment padding.
        if br.left() < STATE_HEADER_BITS * channels:
            if blocks == 0:
                raise SwfAdpcmError("truncated block header")
            break

        blocks += 1
        predictors = [0] * channels
        step_indices = [0] * channels
        for ch in range(channels):
            predictor = br.read_sbits(16)
            step_index = br.read_bits(6)
            if step_index > 88:
                raise SwfAdpcmError("invalid step index in block header")
            predictors[ch] = predictor
            step_indices[ch] = step_index
            samples.append(predictor)

        frames = 0
        while frames < MAX_DELTA_FRAMES and br.left() >= frame_bits:
            for ch in range(channels):
                code = br.read_bits(code_bits)
                predictors[ch], step_indices[ch] = _expand_code(
                    code, code_bits, predictors[ch], step_indices[ch]
                )
                samples.append(predictors[ch])
            frames += 1

        # A block only ends early on the natural (final) tail block, whose
        # remaining bits cannot fill another interleaved frame; reaching the
        # 4095-frame cap means this block is full and another header may follow.
        if frames < MAX_DELTA_FRAMES:
            break

    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    per_channel = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "code_bits": code_bits,
        "blocks": blocks,
        "samples": per_channel,
        "duration": round(per_channel / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
    }
