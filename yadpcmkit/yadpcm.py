"""Yamaha ADPCM (``ADPCM_YAMAHA``) and Sega Dreamcast AICA (``ADPCM_AICA``).

The nibble expansion rules mirror FFmpeg's ``libavcodec/adpcm.c``.

``ADPCM_YAMAHA``
    * Two nibbles per byte, **low nibble first**, then the high nibble.
    * Mono: both nibbles update channel 0.  Stereo: the low nibble updates
      channel 0 and the high nibble updates channel 1 (interleaved output).
    * ``predictor += (step * delta) / 8`` where ``/`` truncates towards zero
      (C integer division) and ``delta`` is signed.  The predictor is clipped
      to the signed 16-bit range.
    * ``step = (step * scale) >> 8`` clipped to ``127 .. 24567``.
    * A zero step re-primes the channel with ``predictor = 0, step = 127``.

``ADPCM_AICA``
    * A packet payload is split into ``channels`` equal, contiguous planar
      blocks: block ``n`` belongs to channel ``n``.  Every block is decoded
      low nibble first.
    * ``diff = ((2 * (nibble & 7) + 1) * step) >> 3`` with the sign taken from
      bit 3; the predictor is clipped to the signed 16-bit range and the step
      index to ``0 .. 88`` (standard IMA tables).

Container framing (``.yadp``) is documented in ``README.md``.
"""
import struct
import sys
import zlib
from array import array

HEADER = struct.Struct("<4sBBBBHH")
PACKET_LEN = struct.Struct("<I")
MAGIC = b"YADP"

MODE_YAMAHA = 0
MODE_AICA = 1
_MODE_NAMES = {MODE_YAMAHA: "yamaha", MODE_AICA: "aica"}
_MAX_CHANNELS = {MODE_YAMAHA: 2, MODE_AICA: 4}

# --- ADPCM_YAMAHA tables (ff_adpcm_yamaha_difflookup / indexscale) ---------
YAMAHA_DIFF_LOOKUP = (
     1,  3,  5,  7,  9,  11,  13,  15,
    -1, -3, -5, -7, -9, -11, -13, -15,
)
YAMAHA_INDEX_SCALE = (
    230, 230, 230, 230, 307, 409, 512, 614,
    230, 230, 230, 230, 307, 409, 512, 614,
)
YAMAHA_STEP_MIN = 127
YAMAHA_STEP_MAX = 24567

# Backwards-compatible aliases for the original table names.
DIFF_LOOKUP = YAMAHA_DIFF_LOOKUP
INDEX_SCALE = YAMAHA_INDEX_SCALE

# --- ADPCM_AICA tables (ff_adpcm_index_table / ff_adpcm_step_table) --------
AICA_INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)
AICA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
    598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707,
    1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635,
    13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
AICA_STEP_INDEX_MAX = len(AICA_STEP_TABLE) - 1  # 88


class YadpcmError(ValueError):
    """Raised for malformed ``.yadp`` containers."""


def _clip16(value: int) -> int:
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def _trunc_div8(value: int) -> int:
    """``value / 8`` with C truncation towards zero (Python ``//`` floors)."""
    if value < 0:
        return -((-value) >> 3)
    return value >> 3


def _yamaha_nibble(state: list[int], nibble: int) -> int:
    predictor, step = state
    if step == 0:
        predictor = 0
        step = YAMAHA_STEP_MIN
    predictor = _clip16(predictor + _trunc_div8(step * YAMAHA_DIFF_LOOKUP[nibble]))
    step = (step * YAMAHA_INDEX_SCALE[nibble]) >> 8
    step = max(YAMAHA_STEP_MIN, min(YAMAHA_STEP_MAX, step))
    state[0] = predictor
    state[1] = step
    return predictor


def _aica_nibble(state: list[int], nibble: int) -> int:
    predictor, step_index = state
    step = AICA_STEP_TABLE[step_index]
    diff = ((2 * (nibble & 0x07) + 1) * step) >> 3
    predictor = predictor - diff if nibble & 0x08 else predictor + diff
    predictor = _clip16(predictor)
    step_index += AICA_INDEX_TABLE[nibble]
    step_index = max(0, min(AICA_STEP_INDEX_MAX, step_index))
    state[0] = predictor
    state[1] = step_index
    return predictor


# The original private helper was the Yamaha expander.
_expand = _yamaha_nibble


def _initial_states(channels: int) -> list[list[int]]:
    # Both codecs start with a zero predictor.  Yamaha's zero step re-primes
    # itself to 127 on the first nibble; AICA's step index 0 uses step 7.
    return [[0, 0] for _ in range(channels)]


def _decode_yamaha(pkt: bytes, states: list[list[int]]) -> list[int]:
    out: list[int] = []
    if len(states) == 1:
        state = states[0]
        for byte in pkt:
            out.append(_yamaha_nibble(state, byte & 0x0F))
            out.append(_yamaha_nibble(state, byte >> 4))
    else:
        left, right = states[0], states[1]
        for byte in pkt:
            out.append(_yamaha_nibble(left, byte & 0x0F))
            out.append(_yamaha_nibble(right, byte >> 4))
    return out


def _decode_aica(pkt: bytes, states: list[list[int]]) -> list[int]:
    channels = len(states)
    plane_len = len(pkt) // channels
    planes: list[list[int]] = []
    for channel in range(channels):
        state = states[channel]
        start = plane_len * channel
        plane: list[int] = []
        for byte in pkt[start : start + plane_len]:
            plane.append(_aica_nibble(state, byte & 0x0F))
            plane.append(_aica_nibble(state, byte >> 4))
        planes.append(plane)
    out: list[int] = []
    for frame in range(plane_len * 2):
        for plane in planes:
            out.append(plane[frame])
    return out


def _parse_header(buf: bytes):
    if len(buf) < HEADER.size:
        raise YadpcmError("missing YADP header")
    magic, mode, channels, reset_pkt, reserved, sample_rate, num_packets = HEADER.unpack_from(buf, 0)
    if magic != MAGIC:
        raise YadpcmError("missing YADP header")
    if mode not in _MODE_NAMES:
        raise YadpcmError(f"invalid mode {mode}")
    if not 1 <= channels <= _MAX_CHANNELS[mode]:
        raise YadpcmError(f"invalid channel count {channels} for {_MODE_NAMES[mode]}")
    if reset_pkt not in (0, 1):
        raise YadpcmError(f"invalid reset_per_packet flag {reset_pkt}")
    if reserved != 0:
        raise YadpcmError("non-zero reserved header byte")
    if sample_rate == 0:
        raise YadpcmError("invalid sample rate")
    return mode, channels, bool(reset_pkt), sample_rate, num_packets


def decode(data: bytes):
    """Decode a ``.yadp`` buffer.

    Returns ``(mode_name, channels, sample_rate, num_packets, pcm)`` where
    ``pcm`` is a list of interleaved signed 16-bit samples.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise YadpcmError("input must be bytes")
    buf = bytes(data)
    mode, channels, reset_per_packet, sample_rate, num_packets = _parse_header(buf)

    states = _initial_states(channels)
    pcm: list[int] = []
    pos = HEADER.size
    for index in range(num_packets):
        if pos + PACKET_LEN.size > len(buf):
            raise YadpcmError("truncated packet header")
        (pkt_len,) = PACKET_LEN.unpack_from(buf, pos)
        pos += PACKET_LEN.size
        if pkt_len == 0:
            raise YadpcmError("empty packet payload")
        if pkt_len > len(buf) - pos:
            raise YadpcmError("truncated packet payload")
        if mode == MODE_AICA and pkt_len % channels:
            raise YadpcmError("unaligned AICA packet payload")
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        # Per-packet reset: packet 0 always starts from the initial state.
        if reset_per_packet and index:
            states = _initial_states(channels)
        if mode == MODE_YAMAHA:
            pcm.extend(_decode_yamaha(pkt, states))
        else:
            pcm.extend(_decode_aica(pkt, states))

    if pos != len(buf):
        raise YadpcmError("trailing data after packets")
    return _MODE_NAMES[mode], channels, sample_rate, num_packets, pcm


def parse(data: bytes) -> dict:
    mode_name, channels, sample_rate, num_packets, pcm = decode(data)
    frames = len(pcm) // channels

    raw_pcm = array("h", pcm)
    if sys.byteorder == "big":
        raw_pcm.byteswap()
    raw_pcm = raw_pcm.tobytes()

    return {
        "mode": mode_name,
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": frames,
        "duration": round(frames / sample_rate, 6),
        "peak": max((abs(s) for s in pcm), default=0),
        "crc32": f"{zlib.crc32(raw_pcm) & 0xFFFFFFFF:08x}",
        "first_samples": pcm[:8],
    }
