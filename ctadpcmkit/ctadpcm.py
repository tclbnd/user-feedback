"""Creative Technology 4-bit ADPCM (ADPCM_CT) audio decoder.

The codec follows the Creative/FFmpeg ADPCM_CT specification (see
``libavcodec/adpcm.c``: ``ff_adpcm_cta_init`` and
``adpcm_ct_expand_nibble``):

* every channel starts with predictor ``0`` and step size ``512``;
* the 4-bit nibble holds a sign bit (``0x8``) and a 3-bit magnitude;
* the predictor is reconstructed with
  ``diff = ((2 * magnitude + 1) * step) >> 3`` and clamped to the
  signed 16-bit range;
* the step is adapted with the fixed Creative table and only has a
  lower clamp of ``16`` (there is deliberately no upper clamp);
* within a byte the low nibble is the earlier sample and the high
  nibble the later one, and for stereo a byte's low nibble belongs to
  the left channel and its high nibble to the right channel.
"""
import struct
import zlib


class CtAdpcmError(ValueError):
    pass


#: Creative Technology step-size adaptation multipliers (Q8 fractions).
ADAPTATION_TABLE = (230, 230, 230, 230, 307, 409, 512, 614)

#: Initial predictor value for a fresh channel state.
INITIAL_PREDICTOR = 0

#: Initial step size mandated by the ADPCM_CT specification.
INITIAL_STEP = 512

#: Only a lower bound is applied to the adapted step size.
MIN_STEP = 16

MAGIC = b"CTAD"
HEADER_SIZE = 12


def _expand(state: list, nibble: int) -> int:
    """Decode one 4-bit nibble against a mutable ``[predictor, step]``.

    Mirrors FFmpeg's ``adpcm_ct_expand_nibble`` exactly, including the
    signed 16-bit predictor clamp and the step-size adaptation that is
    floored at :data:`MIN_STEP` but never capped.
    """
    predictor, step = state[0], state[1]
    sign = nibble & 0x08
    magnitude = nibble & 0x07
    diff = ((2 * magnitude + 1) * step) >> 3
    if sign:
        predictor -= diff
    else:
        predictor += diff
    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768
    step = (ADAPTATION_TABLE[magnitude] * step) >> 8
    if step < MIN_STEP:
        step = MIN_STEP
    state[0] = predictor
    state[1] = step
    return predictor


def _initial_state(channels: int) -> list:
    return [[INITIAL_PREDICTOR, INITIAL_STEP] for _ in range(channels)]


def _decode_packet(pkt: bytes, channels: int, states: list) -> list:
    """Decode one packet into interleaved signed 16-bit PCM samples."""
    pcm = []
    if channels == 1:
        # FFmpeg processes the low nibble of every byte first, then the
        # high nibbles; low nibble = earlier sample within the byte.
        for byte in pkt:
            pcm.append(_expand(states[0], byte & 0x0F))
        for byte in pkt:
            pcm.append(_expand(states[0], (byte >> 4) & 0x0F))
    else:
        # Stereo: each byte carries a left (low nibble) and a right
        # (high nibble) sample.  Decode left samples in byte order, then
        # right samples in byte order, interleaving the two channels into
        # output frames.  Each channel keeps its own predictor/step.
        left = [_expand(states[0], byte & 0x0F) for byte in pkt]
        right = [_expand(states[1], (byte >> 4) & 0x0F) for byte in pkt]
        for left_sample, right_sample in zip(left, right):
            pcm.append(left_sample)
            pcm.append(right_sample)
    return pcm


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CtAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:4] != MAGIC:
        raise CtAdpcmError("missing CTAD container header")
    channels, reset_per_packet, reserved, sample_rate, num_packets = \
        struct.unpack_from("<BBHHH", buf, 4)
    if channels not in (1, 2):
        raise CtAdpcmError("invalid channel count in header")
    if reset_per_packet not in (0, 1):
        raise CtAdpcmError("invalid reset_per_packet flag in header")
    if reserved != 0:
        raise CtAdpcmError("non-zero reserved field in header")
    if sample_rate == 0:
        raise CtAdpcmError("invalid sample rate in header")

    pos = HEADER_SIZE
    states = _initial_state(channels)
    pcm = []
    decoded_packets = 0
    for _ in range(num_packets):
        if pos + 4 > len(buf):
            raise CtAdpcmError("truncated packet length prefix")
        (pkt_len,) = struct.unpack_from("<I", buf, pos)
        pos += 4
        if pkt_len == 0:
            raise CtAdpcmError("empty packet payload")
        if pos + pkt_len > len(buf):
            raise CtAdpcmError("truncated packet payload")
        if reset_per_packet:
            states = _initial_state(channels)
        pkt = buf[pos:pos + pkt_len]
        pos += pkt_len
        pcm.extend(_decode_packet(pkt, channels, states))
        decoded_packets += 1

    if pos != len(buf):
        raise CtAdpcmError("trailing bytes after final packet")
    if num_packets == 0:
        raise CtAdpcmError("container holds no packets")

    total_frames = len(pcm) // channels
    raw = struct.pack(f"<{len(pcm)}h", *pcm) if pcm else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": decoded_packets,
        "samples": total_frames,
        "duration": round(total_frames / sample_rate, 6),
        "peak": max((abs(s) for s in pcm), default=0),
        "crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
        "first_samples": pcm[:8],
    }
