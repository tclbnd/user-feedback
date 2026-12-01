"""Cuberoot-Delta-Exact CBD2_DPCM stream parser and decoder.

Implements FFmpeg ``AV_CODEC_ID_CBD2_DPCM`` (``libavcodec/dpcm.c``):

* each payload byte is a signed code ``n`` in ``[-128, 127]`` selecting an
  entry of the cube-root delta table;
* the table value is ``trunc(n**3 / 32)`` (C integer division truncates
  toward zero, unlike Python's floor division);
* odd codes are *absolute*: the per-channel predictor is replaced by the
  (signed 16-bit saturated) table value;
* even codes are *delta*: the table value is added to the predictor and the
  result is saturated to ``[-32768, 32767]`` (never wrapped);
* stereo payloads interleave channels as ``L, R, L, R, ...`` and the two
  predictor states persist across packet boundaries.
"""
import struct
import zlib

HEADER_SIZE = 16
MAGIC = b"CBD2DPCM"


class Cbd2Error(ValueError):
    pass


def _build_delta_table():
    """trunc(n**3 / 32) for every signed code n in [-128, 127].

    The cube root scaling keeps small deltas exact while large codes grow
    toward full scale. Division truncates toward zero to match the C
    reference implementation.
    """
    table = []
    for n in range(-128, 128):
        magnitude = (abs(n) ** 3) // 32
        table.append(magnitude if n >= 0 else -magnitude)
    return tuple(table)


DELTA_TABLE = _build_delta_table()


def _saturate16(value: int) -> int:
    """Clamp to the signed 16-bit PCM range instead of wrapping."""
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Cbd2Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise Cbd2Error("invalid CBD2DPCM header")

    sample_rate, channels, reserved, packet_count = struct.unpack_from(
        "<HBBI", buf, 8
    )
    if sample_rate == 0:
        raise Cbd2Error("sample rate must be non-zero")
    if channels not in (1, 2):
        raise Cbd2Error("channels must be 1 (mono) or 2 (stereo)")
    if reserved != 0:
        raise Cbd2Error("reserved header byte must be zero")

    table = DELTA_TABLE
    samples = []
    # Predictor state survives packet boundaries; reset once per stream.
    state = [0, 0]
    channel = 0
    pos = HEADER_SIZE

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise Cbd2Error("truncated packet length prefix")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len == 0:
            raise Cbd2Error("empty packet")
        if pos + pkt_len > len(buf):
            raise Cbd2Error("truncated packet payload")
        if channels == 2 and pkt_len % 2:
            raise Cbd2Error("stereo packet must have an even byte length")

        end = pos + pkt_len
        while pos < end:
            n = buf[pos] - 128
            delta = table[n + 128]
            if n & 1:
                # Absolute code: replace the predictor outright.
                state[channel] = _saturate16(delta)
            else:
                # Delta code: accumulate, then saturate (never wrap).
                state[channel] = _saturate16(state[channel] + delta)
            samples.append(state[channel])
            channel ^= (channels - 1)
            pos += 1

    if pos != len(buf):
        raise Cbd2Error("trailing bytes after final packet")

    samples_per_channel = len(samples) // channels
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": samples_per_channel,
        "duration": round(samples_per_channel / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
