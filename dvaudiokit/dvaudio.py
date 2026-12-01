"""IEC 61834 DV Audio (DVAUDIO) container parser and stereo decoder."""
import struct
import zlib

FREQ_TABLE = (48000, 44100, 32000)


class DvAudioError(ValueError):
    pass


def _decode_12bit_linear(code: int) -> int:
    signed = code - 0x1000 if (code & 0x800) else code
    return signed << 4


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise DvAudioError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"DVAUDPK0":
        raise DvAudioError("invalid DVAUDPK0 header")

    block_size, bits_per_sample, _flags, frame_count = struct.unpack_from("<HBBI", buf, 8)
    if block_size not in (7200, 8640):
        raise DvAudioError(f"unsupported block size: {block_size}")
    if bits_per_sample not in (12, 16):
        raise DvAudioError(f"unsupported bits per sample: {bits_per_sample}")

    is_pal = block_size == 8640
    is_12bit = bits_per_sample == 12
    default_nb = (1280 if is_pal else 1067) if is_12bit else (1920 if is_pal else 1600)
    right_delta = 3600

    pos = 16
    sample_rate = 0
    frame_samples: list[int] = []
    samples: list[int] = []

    for _ in range(frame_count):
        if pos + 4 > len(buf):
            raise DvAudioError("truncated frame length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise DvAudioError("truncated frame payload")
        frame = buf[pos : pos + pkt_size]
        pos += pkt_size

        freq_code = (frame[247] >> 3) & 0x07 if len(frame) > 247 else 0
        sample_rate = FREQ_TABLE[freq_code] if freq_code < len(FREQ_TABLE) else 48000
        nb = default_nb
        frame_samples.append(nb)

        if is_12bit:
            for i in range(nb):
                block_idx = i // 24
                slot = i % 24
                off = block_idx * 80 + 8 + slot * 3
                if off + 3 > len(frame):
                    break
                b0, b1, b2 = frame[off], frame[off + 1], frame[off + 2]
                lc = (b0 << 4) | (b1 >> 4)
                rc = ((b1 & 0x0F) << 8) | b2
                samples.append(_decode_12bit_linear(lc))
                samples.append(_decode_12bit_linear(rc))
        else:
            for i in range(nb):
                block_idx = i // 36
                slot = i % 36
                off = block_idx * 80 + 8 + slot * 2
                if off + right_delta + 2 > len(frame):
                    break
                l_val = struct.unpack_from(">h", frame, off)[0]
                r_val = struct.unpack_from(">h", frame, off + right_delta)[0]
                samples.append(l_val)
                samples.append(r_val)

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // 2
    duration = round(per_ch / sample_rate, 6) if sample_rate > 0 else 0.0
    return {
        "system": "PAL" if is_pal else "NTSC",
        "bits_per_sample": bits_per_sample,
        "channels": 2,
        "sample_rate": sample_rate,
        "frames": frame_count,
        "frame_samples": frame_samples,
        "samples": per_ch,
        "duration": duration,
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
