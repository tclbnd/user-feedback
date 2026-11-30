"""Electronic Arts Maxis XA ADPCM container parser and audio decoder."""
import struct
import zlib

# FFmpeg libavcodec/adpcm.data: ea_adpcm_table[5][2] (flattened).
# Row index is taken from the high nibble of the block control byte.
EA_ADPCM_TABLE = (
    0, 240, 460, 392, 0,
    0, 0, -208, -220, 0,
)

class MaxisError(ValueError):
    pass


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def _sext4(v: int) -> int:
    v &= 0x0F
    return v - 16 if v >= 8 else v


def _decode_sample(nib: int, shift: int, c0: int, c1: int,
                   s1: int, s2: int) -> int:
    """Reconstruct one PCM sample per AV_CODEC_ID_ADPCM_EA_MAXIS_XA.

    The sign-extended 4-bit residual is shifted *up* by the block shift
    and combined with the second-order predictor history; the 8-bit
    arithmetic shift uses a +128 rounding bias before truncation.
    """
    predictor = (s1 * c0) + (s2 * c1)
    val = ((_sext4(nib) << shift) + predictor + 128) >> 8
    return _clip_s16(val)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MaxisError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"MAXISXA0":
        raise MaxisError("invalid MAXISXA0 header")

    sample_rate, channels, flags, data_size = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise MaxisError("invalid sample rate")
    if channels not in (1, 2):
        raise MaxisError("invalid channel count")
    if flags != 0:
        raise MaxisError("non-zero reserved flags")

    available = len(buf) - 16
    if data_size != available:
        raise MaxisError("data_size does not match payload length")
    if data_size <= 0:
        raise MaxisError("empty payload")

    payload = buf[16:]
    block_size = 15 * channels

    # Per-channel second-order predictor history, preserved across blocks
    # exactly as AVCodecContext keeps state between EA Maxis XA packets.
    s1 = [0, 0]
    s2 = [0, 0]

    samples: list[int] = []
    blocks = 0

    for pos in range(0, len(payload), block_size):
        blk = payload[pos:pos + block_size]

        if channels == 1:
            # Mono block: [control][14 data bytes -> 28 nibbles].
            if len(blk) < 2:
                # Header-only or empty tail: no complete data byte pair.
                continue
            blocks += 1
            ctrl = blk[0]
            idx = ctrl >> 4
            c0 = EA_ADPCM_TABLE[idx]
            c1 = EA_ADPCM_TABLE[idx + 5]
            shift = ctrl & 0x0F
            for b in blk[1:]:
                for nib in (b >> 4, b & 0x0F):
                    val = _decode_sample(nib, shift, c0, c1, s1[0], s2[0])
                    s2[0] = s1[0]
                    s1[0] = val
                    samples.append(val)
        else:
            # Stereo block, deinterleaved per FFmpeg libavformat/xa.c:
            # [L control][R control][L0|R0][L1|R1]...[L13|R13], each data
            # byte carrying the left nibble (high) and right nibble (low).
            if len(blk) < 4:
                # Need both control bytes plus at least one complete pair.
                continue
            blocks += 1
            l_ctrl, r_ctrl = blk[0], blk[1]
            l_idx = l_ctrl >> 4
            r_idx = r_ctrl >> 4
            l_c0 = EA_ADPCM_TABLE[l_idx]
            l_c1 = EA_ADPCM_TABLE[l_idx + 5]
            r_c0 = EA_ADPCM_TABLE[r_idx]
            r_c1 = EA_ADPCM_TABLE[r_idx + 5]
            l_shift = l_ctrl & 0x0F
            r_shift = r_ctrl & 0x0F
            for b in blk[2:]:
                l_val = _decode_sample(b >> 4, l_shift, l_c0, l_c1,
                                       s1[0], s2[0])
                s2[0] = s1[0]
                s1[0] = l_val
                r_val = _decode_sample(b & 0x0F, r_shift, r_c0, r_c1,
                                       s1[1], s2[1])
                s2[1] = s1[1]
                s1[1] = r_val
                samples.append(l_val)
                samples.append(r_val)

    if not samples:
        raise MaxisError("payload produced no decoded samples")

    pcm = struct.pack(f"<{len(samples)}h", *samples)
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "blocks": blocks,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max(abs(s) for s in samples),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
