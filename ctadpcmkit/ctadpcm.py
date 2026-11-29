"""Creative Technology 4-bit ADPCM (ADPCM_CT) audio decoder."""
import struct
import zlib


class CtAdpcmError(ValueError):
    pass


ADAPTATION_TABLE = (230, 230, 230, 230, 307, 409, 512, 614)


def _expand(state: list[int], nibble: int) -> int:
    pred, step = state[0], state[1]
    sign = nibble & 8
    delta = nibble & 7
    diff = ((2 * delta + 1) * step) >> 3
    pred = max(-32768, min(32767, pred + (-diff if sign else diff)))
    step = max(16, min(32767, (ADAPTATION_TABLE[delta] * step) >> 8))
    state[0] = pred
    state[1] = step
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CtAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"CTAD":
        raise CtAdpcmError("missing CTAD container header")
    channels, reset_pkt, reserved, sample_rate, num_packets = struct.unpack_from("<BBHHH", buf, 4)
    if channels not in (1, 2) or sample_rate == 0:
        raise CtAdpcmError("invalid header")
    pos = 12
    pcm = []
    for _ in range(num_packets):
        plen = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + plen]
        pos += plen
        states = [[0, 127] for _ in range(channels)]
        for b in pkt:
            lo, hi = b & 0x0F, (b >> 4) & 0x0F
            if channels == 1:
                pcm.append(_expand(states[0], lo))
                pcm.append(_expand(states[0], hi))
            else:
                pcm.append(_expand(states[0], lo))
                pcm.append(_expand(states[1], hi))
    total_frames = len(pcm) // channels
    raw = struct.pack(f"<{len(pcm)}h", *pcm) if pcm else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": total_frames,
        "duration": round(total_frames / sample_rate, 6),
        "peak": max((abs(s) for s in pcm), default=0),
        "crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
        "first_samples": pcm[:8],
    }
