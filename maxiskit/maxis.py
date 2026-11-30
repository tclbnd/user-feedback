"""Electronic Arts Maxis XA ADPCM container parser and audio decoder."""
import struct
import zlib

EA_ADPCM_TABLE = (
    0, 240, 460, 392,
    0, 0, -208, -220,
    0, 1, 3, 4,
    7, 8, 10, 11,
    0, -1, -3, -4,
)


class MaxisError(ValueError):
    pass


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def _sext4(v: int) -> int:
    v &= 0x0F
    return v - 16 if v >= 8 else v


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MaxisError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"MAXISXA0":
        raise MaxisError("invalid MAXISXA0 header")

    sample_rate, channels, _flags, data_size = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise MaxisError("invalid sample rate")
    if channels not in (1, 2):
        raise MaxisError("invalid channel count")

    payload = buf[16 : 16 + min(data_size, len(buf) - 16)]
    block_size = 15 * channels
    samples: list[int] = []
    blocks = 0

    for pos in range(0, len(payload), block_size):
        blk = payload[pos : pos + block_size]
        if len(blk) < 2:
            continue
        blocks += 1
        ctrl = blk[0]
        idx = ctrl >> 4
        c0 = EA_ADPCM_TABLE[idx]
        c1 = EA_ADPCM_TABLE[idx + 4]
        sh = 8 + (ctrl & 0x0F)
        s1 = [0, 0]
        s2 = [0, 0]

        if channels == 1:
            for b in blk[1:]:
                for nib in (b >> 4, b & 0x0F):
                    val = ((_sext4(nib) << sh) + s1[0] * c0 + s2[0] * c1) >> 8
                    s2[0] = s1[0]
                    s1[0] = _clip_s16(val)
                    samples.append(s1[0])
        else:
            for b in blk[1:]:
                for ch, nib in ((0, b >> 4), (1, b & 0x0F)):
                    val = ((_sext4(nib) << sh) + s1[ch] * c0 + s2[ch] * c1) >> 8
                    s2[ch] = s1[ch]
                    s1[ch] = _clip_s16(val)
                    samples.append(s1[ch])

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "blocks": blocks,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
