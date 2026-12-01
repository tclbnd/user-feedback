"""Argonaut Games ADPCM_ARGO container parser and audio decoder."""
import struct
import zlib

ARGO_CH_BLOCK_SIZE = 17
ARGO_BLOCK_SAMPLES = 32


class ArgoError(ValueError):
    pass


def _sign_ext4(val: int) -> int:
    val &= 0x0F
    return val - 16 if val >= 8 else val


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _expand_nibble(state: list[int], nibble: int, shift: int, flag: int) -> int:
    sample = _sign_ext4(nibble) * (1 << shift)
    if flag:
        sample += (8 * state[0]) - (4 * state[1])
    else:
        sample += 4 * state[0]
    out = _clip_s16(sample >> 2)
    state[1] = state[0]
    state[0] = out
    return out


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise ArgoError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"ARGOADPC":
        raise ArgoError("invalid ARGOADPC header")

    sample_rate, channels, _flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or channels not in (1, 2):
        raise ArgoError("invalid ARGO parameters")

    samples: list[int] = []
    total_blocks = 0
    pos = 16
    block_align = ARGO_CH_BLOCK_SIZE * channels

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise ArgoError("truncated packet length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise ArgoError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        nblocks = pkt_size // block_align
        total_blocks += nblocks
        for bidx in range(nblocks):
            base = bidx * block_align
            states = [[0, 0] for _ in range(channels)]
            if channels == 1:
                ctrl = pkt[base]
                shift = ctrl >> 4
                flag = ctrl & 0x01
                for byte in pkt[base + 1 : base + ARGO_CH_BLOCK_SIZE]:
                    samples.append(_expand_nibble(states[0], byte & 0x0F, shift, flag))
                    samples.append(_expand_nibble(states[0], byte >> 4, shift, flag))
            else:
                ctrl0 = pkt[base]
                ctrl1 = pkt[base + 1]
                s0, f0 = ctrl0 >> 4, ctrl0 & 0x01
                s1, f1 = ctrl1 >> 4, ctrl1 & 0x01
                body = pkt[base + 2 : base + block_align]
                for i in range(0, len(body), 2):
                    bl, br = body[i], body[i + 1]
                    samples.append(_expand_nibble(states[0], bl & 0x0F, s0, f0))
                    samples.append(_expand_nibble(states[1], br & 0x0F, s1, f1))
                    samples.append(_expand_nibble(states[0], bl >> 4, s0, f0))
                    samples.append(_expand_nibble(states[1], br >> 4, s1, f1))

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = total_blocks * ARGO_BLOCK_SAMPLES
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "blocks": total_blocks,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
