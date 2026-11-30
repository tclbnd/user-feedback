"""Capcom MT Framework IMA ADPCM container parser and audio decoder.

Implements the raw ``ADPCM_IMA_MTF`` nibble stream as handled by FFmpeg's
``libavcodec/adpcm.c`` (``AV_CODEC_ID_ADPCM_IMA_MTF``).  Compared with plain
IMA WAV data the MT Framework variant differs in two framing details:

* every byte is decoded **high nibble first** (IMA WAV consumes the low
  nibble first);
* stereo streams group whole bytes per channel: even-indexed bytes carry the
  two left-channel nibbles and odd-indexed bytes the two right-channel
  nibbles, each pair yielding the interleaved frame ``[L, L, R, R]``.

The predictor / step-index update itself is the standard IMA expansion shared
with ``ff_adpcm_ima_expand_nibble``.  Decoder state lives for the whole stream
and is carried across packets (empty packets included), matching the codec
instance state FFmpeg keeps between frames.
"""
import struct
import zlib

HEADER_SIZE = 16
PACKET_HDR_SIZE = 4
MAGIC = b"MTFADPCM"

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


class MtfError(ValueError):
    pass


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def _expand_nibble(state: list, nibble: int) -> int:
    """Decode one IMA nibble with MTF predictor state.

    ``state`` is ``[predictor, step_index]`` and is updated in place, exactly
    like FFmpeg's ``ff_adpcm_ima_expand_nibble`` used by the MTF decoder:
    the step-index table and the ``[0, 88]`` clamp are the standard IMA ones.
    """
    step = ADPCM_STEP_TABLE[state[1]]
    diff = step >> 3
    if nibble & 4:
        diff += step
    if nibble & 2:
        diff += step >> 1
    if nibble & 1:
        diff += step >> 2
    val = state[0] - diff if (nibble & 8) else state[0] + diff
    state[0] = _clip_s16(val)
    state[1] = max(0, min(88, state[1] + IMA_INDEX_TABLE[nibble]))
    return state[0]


def _decode_packet(pkt: bytes, channels: int, states: list, out: list) -> None:
    """Append decoded interleaved PCM samples for one packet.

    MTF reads each byte high nibble first.  For mono both nibbles feed the
    single channel.  For stereo whole bytes are dedicated to one channel
    (even byte -> left, odd byte -> right); each byte pair emits the
    interleaved frame ``[L, L, R, R]``.  ``states`` is mutated so the
    predictor and step index survive into the next packet.
    """
    if channels == 1:
        state = states[0]
        for byte in pkt:
            out.append(_expand_nibble(state, byte >> 4))
            out.append(_expand_nibble(state, byte & 0x0F))
        return

    left, right = states[0], states[1]
    i = 0
    n = len(pkt)
    while i + 1 < n:
        lb = pkt[i]
        rb = pkt[i + 1]
        out.append(_expand_nibble(left, lb >> 4))
        out.append(_expand_nibble(left, lb & 0x0F))
        out.append(_expand_nibble(right, rb >> 4))
        out.append(_expand_nibble(right, rb & 0x0F))
        i += 2
    if i < n:  # pragma: no cover - guarded earlier for stereo, kept for safety
        raise MtfError("stereo packet must have an even byte length")


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MtfError("input must be bytes-like")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise MtfError("invalid MTFADPCM header")

    sample_rate, channels, flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise MtfError("invalid sample rate: must be greater than zero")
    if channels not in (1, 2):
        raise MtfError(f"invalid channel count: {channels} (expected 1 or 2)")
    if flags != 0:
        raise MtfError(f"invalid flags: 0x{flags:02x} (reserved, must be 0)")

    # One continuous decoder state per channel for the whole container, so
    # predictor and step index persist across every packet boundary.
    states = [[0, 0] for _ in range(channels)]
    samples: list = []
    pos = HEADER_SIZE

    for _ in range(packet_count):
        if pos + PACKET_HDR_SIZE > len(buf):
            raise MtfError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += PACKET_HDR_SIZE
        if pkt_size > len(buf) - pos:
            raise MtfError("truncated packet payload")
        if channels == 2 and pkt_size & 1:
            raise MtfError("stereo packet must have an even byte length")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size
        # Empty packets are legal: they simply leave the state untouched.
        _decode_packet(pkt, channels, states, samples)

    if pos != len(buf):
        raise MtfError("trailing bytes after last packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
