"""Yamaha ADPCM (YMZ280B) and Sega Dreamcast AICA 4-bit ADPCM decoder."""
import struct
import zlib


class YadpcmError(ValueError):
    pass


DIFF_LOOKUP = (
     1,  3,  5,  7,  9,  11,  13,  15,
    -1, -3, -5, -7, -9, -11, -13, -15,
)

INDEX_SCALE = (
    230, 230, 230, 230, 307, 409, 512, 614,
    230, 230, 230, 230, 307, 409, 512, 614,
)


def _expand(state: list[int], nibble: int) -> int:
    pred, step = state[0], state[1]
    if step == 0:
        pred = 0
        step = 127
    pred = max(-32768, min(32767, pred + ((step * DIFF_LOOKUP[nibble]) >> 3)))
    step = max(1, min(32767, (step * INDEX_SCALE[nibble]) >> 8))
    state[0] = pred
    state[1] = step
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise YadpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"YADP":
        raise YadpcmError("missing YADP header")
    mode, channels, reset_pkt, reserved, sample_rate, num_packets = struct.unpack_from("<BBBBHH", buf, 4)
    if sample_rate == 0 or channels == 0:
        raise YadpcmError("invalid header")
    if mode != 0:
        raise YadpcmError("AICA mode is not implemented")
    pos = 12
    pcm_samples: list[int] = []
    for _ in range(num_packets):
        if pos + 4 > len(buf):
            raise YadpcmError("truncated packet header")
        plen = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + plen]
        pos += plen
        states = [[0, 0] for _ in range(channels)]
        for b in pkt:
            hi = (b >> 4) & 0x0F
            lo = b & 0x0F
            if channels == 1:
                pcm_samples.append(_expand(states[0], hi))
                pcm_samples.append(_expand(states[0], lo))
            else:
                pcm_samples.append(_expand(states[0], hi))
                pcm_samples.append(_expand(states[1], lo))
    total_frames = len(pcm_samples) // channels
    raw_pcm = struct.pack(f"<{len(pcm_samples)}h", *pcm_samples) if pcm_samples else b""
    return {
        "mode": "yamaha",
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": total_frames,
        "duration": round(total_frames / sample_rate, 6),
        "peak": max((abs(s) for s in pcm_samples), default=0),
        "crc32": f"{zlib.crc32(raw_pcm) & 0xFFFFFFFF:08x}",
        "first_samples": pcm_samples[:8],
    }
