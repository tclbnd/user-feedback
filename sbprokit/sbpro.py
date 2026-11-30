"""Creative Sound Blaster Pro 2/3/4-bit ADPCM container parser and decoder."""
import struct
import zlib


class SbProError(ValueError):
    pass


def _expand(state: list[int], nibble: int, size: int) -> int:
    sign = nibble & (1 << (size - 1))
    delta = nibble & ((1 << (size - 1)) - 1)
    diff = delta << (7 + state[1])
    val = state[0] - diff if sign else state[0] + diff
    state[0] = max(-16384, min(16256, val))
    if delta >= 6 and state[1] < 3:
        state[1] += 1
    elif delta == 0 and state[1] > 0:
        state[1] -= 1
    return state[0]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SbProError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"SBPRO000":
        raise SbProError("invalid SBPRO000 header")

    sample_rate, channels, bits, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise SbProError("invalid sample rate")
    if channels not in (1, 2):
        raise SbProError("invalid channel count")
    if bits not in (2, 3, 4):
        raise SbProError("invalid bit width")

    pos = 16
    samples: list[int] = []

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise SbProError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise SbProError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size
        if pkt_size == 0:
            continue

        state = [0, 0]
        idx = 0
        for _ch in range(min(channels, pkt_size)):
            state[0] = 128 * (pkt[idx] - 0x80)
            samples.append(state[0])
            idx += 1

        if bits == 4:
            for b in pkt[idx:]:
                samples.append(_expand(state, b >> 4, 4))
                samples.append(_expand(state, b & 0x0F, 4))
        elif bits == 3:
            for b in pkt[idx:]:
                samples.append(_expand(state, b >> 5, 3))
                samples.append(_expand(state, (b >> 2) & 0x07, 3))
                samples.append(_expand(state, b & 0x07, 3))
        else:
            for b in pkt[idx:]:
                samples.append(_expand(state, b & 0x03, 2))
                samples.append(_expand(state, (b >> 2) & 0x03, 2))
                samples.append(_expand(state, (b >> 4) & 0x03, 2))
                samples.append(_expand(state, b >> 6, 2))

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "bits": bits,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
