"""Sony PlayStation SPU ADPCM (ADPCM_PSX) 16-byte block audio decoder."""
import struct
import zlib


class PsxAdpcmError(ValueError):
    pass


FILTERS = (
    (0, 0),
)


def _clamp16(v: int) -> int:
    return -32768 if v < -32768 else (32767 if v > 32767 else v)


def _decode_channel(ch_bytes: bytes) -> tuple:
    out = []
    s1 = 0
    s2 = 0
    blocks = 0
    for off in range(0, len(ch_bytes), 16):
        blk = ch_bytes[off : off + 16]
        hdr = blk[0]
        filt = ((hdr >> 4) & 0x0F) % len(FILTERS)
        shift = hdr & 0x0F
        f0, f1 = FILTERS[filt]
        blocks += 1
        for b in blk[2:16]:
            for nib in ((b >> 4) & 0x0F, b & 0x0F):
                if nib >= 8:
                    nib -= 16
                delta = (nib << 12) >> shift
                pred = (s1 * f0 + s2 * f1) >> 6
                sample = _clamp16(delta + pred)
                out.append(sample)
                s2, s1 = s1, sample
    return out, blocks


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise PsxAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 24 or buf[0:8] != b"PSXADPCM":
        raise PsxAdpcmError("invalid PSXADPCM header")

    sample_rate, channels, _reserved, interleave, data_size = struct.unpack_from("<IHHII", buf, 8)
    if sample_rate <= 0 or channels not in (1, 2):
        raise PsxAdpcmError("invalid stream parameters")
    if 24 + data_size > len(buf) or data_size % (16 * channels) != 0:
        raise PsxAdpcmError("invalid PSXADPCM payload size")

    payload = buf[24 : 24 + data_size]
    if channels == 1:
        interleaved, blocks_per_ch = _decode_channel(payload)
        samples_per_ch = len(interleaved)
    else:
        ch0_raw = bytearray()
        ch1_raw = bytearray()
        for off in range(0, data_size, 32):
            ch0_raw.extend(payload[off : off + 16])
            ch1_raw.extend(payload[off + 16 : off + 32])
        l_pcm, l_blk = _decode_channel(bytes(ch0_raw))
        r_pcm, r_blk = _decode_channel(bytes(ch1_raw))
        samples_per_ch = min(len(l_pcm), len(r_pcm))
        blocks_per_ch = min(l_blk, r_blk)
        interleaved = []
        for lv, rv in zip(l_pcm[:samples_per_ch], r_pcm[:samples_per_ch]):
            interleaved.append(lv)
            interleaved.append(rv)

    pcm = struct.pack(f"<{len(interleaved)}h", *interleaved) if interleaved else b""
    peak = max((abs(s) for s in interleaved), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "interleave": interleave,
        "blocks_per_channel": blocks_per_ch,
        "samples": samples_per_ch,
        "duration": round(samples_per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": interleaved[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
