"""Microsoft ADPCM (ADPCM_MS) container parser and audio decoder."""
import struct
import zlib


class MsAdpcmError(ValueError):
    pass


ADAPTATION_TABLE = (
    230, 230, 230, 230, 307, 409, 512, 614,
    768, 614, 512, 409, 307, 230, 230, 230,
)

ADAPT_COEFF1 = (64, 128, 0, 48, 60, 115, 98)
ADAPT_COEFF2 = (0, -64, 0, 16, 0, -52, -58)


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def _expand_nibble(st: list, nibble: int) -> int:
    pred = (st[3] * st[0] + st[4] * st[1]) >> 6
    snib = nibble - 8
    pred += snib * st[2]
    sample = _clip_s16(pred)
    st[4] = st[3]
    st[3] = sample
    st[2] = max(1, (ADAPTATION_TABLE[nibble] * st[2]) >> 8)
    return sample


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MsAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 20 or buf[:8] != b"MSADPCM0":
        raise MsAdpcmError("invalid MSADPCM0 header")

    channels, block_align, sample_rate, data_size = struct.unpack_from("<HHII", buf, 8)
    if channels not in (1, 2):
        raise MsAdpcmError("invalid channel count")
    if sample_rate == 0 or block_align == 0:
        raise MsAdpcmError("invalid stream parameters")
    if 20 + data_size != len(buf):
        raise MsAdpcmError("payload size mismatch")

    payload = buf[20:]
    samples = []
    block_count = 0
    pos = 0
    hdr_bytes = 7 * channels
    while pos < data_size:
        end = min(pos + block_align, data_size)
        blk = payload[pos:end]
        pos = end
        if len(blk) < hdr_bytes:
            continue

        if channels == 1:
            p0 = blk[0] % 7
            d0, s1_0, s2_0 = struct.unpack_from("<hhh", blk, 1)
            st0 = [ADAPT_COEFF1[p0], ADAPT_COEFF2[p0], d0, s1_0, s2_0]
            samples.append(s1_0)
            samples.append(s2_0)
            for b in blk[7:]:
                samples.append(_expand_nibble(st0, b & 0x0F))
                samples.append(_expand_nibble(st0, b >> 4))
        else:
            p0 = blk[0] % 7
            d0, s1_0, s2_0 = struct.unpack_from("<hhh", blk, 1)
            p1 = blk[7] % 7
            d1, s1_1, s2_1 = struct.unpack_from("<hhh", blk, 8)
            st0 = [ADAPT_COEFF1[p0], ADAPT_COEFF2[p0], d0, s1_0, s2_0]
            st1 = [ADAPT_COEFF1[p1], ADAPT_COEFF2[p1], d1, s1_1, s2_1]
            samples.append(s1_0)
            samples.append(s1_1)
            samples.append(s2_0)
            samples.append(s2_1)
            for b in blk[14:]:
                samples.append(_expand_nibble(st0, b & 0x0F))
                samples.append(_expand_nibble(st1, b >> 4))
        block_count += 1

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "blocks": block_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
