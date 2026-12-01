"""Nintendo BFWAV (FWAV) audio container demuxer and PCM16 decoder."""
import struct
import zlib


class BfwavError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise BfwavError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 0x40 or buf[:4] != b"FWAV":
        raise BfwavError("invalid FWAV header")

    if buf[4:6] != b"\xFE\xFF":
        raise BfwavError("only big-endian FWAV is supported")

    version = struct.unpack_from(">I", buf, 0x08)[0]
    info_off = struct.unpack_from(">I", buf, 0x18)[0]
    data_off = struct.unpack_from(">I", buf, 0x24)[0]

    if info_off + 0x20 > len(buf) or buf[info_off : info_off + 4] != b"INFO":
        raise BfwavError("invalid INFO block")
    if data_off + 8 > len(buf) or buf[data_off : data_off + 4] != b"DATA":
        raise BfwavError("invalid DATA block")

    encoding = buf[info_off + 0x08]
    loop_flag = buf[info_off + 0x09]
    if encoding != 1:
        raise BfwavError("only PCM16 encoding is supported")

    sample_rate, loop_start, num_samples = struct.unpack_from(">III", buf, info_off + 0x0C)
    channels = struct.unpack_from(">I", buf, info_off + 0x1C)[0]
    if sample_rate == 0 or channels != 1:
        raise BfwavError("only mono PCM16 is supported")

    raw = buf[data_off + 8 : data_off + 8 + num_samples * 2]
    if len(raw) < num_samples * 2:
        raise BfwavError("truncated PCM16 data")

    samples = list(struct.unpack(f">{num_samples}h", raw)) if num_samples else []
    looped = bool(loop_flag)
    loop_end = num_samples if looped else 0
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    crc32 = f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}"
    return {
        "endian": "big",
        "version": version,
        "codec": "pcm16",
        "channels": 1,
        "sample_rate": sample_rate,
        "looped": looped,
        "loop_start": loop_start,
        "loop_end": loop_end,
        "samples": num_samples,
        "duration": round(num_samples / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": crc32,
        "streams": [
            {
                "kind": "audio",
                "codec": "pcm16",
                "sample_rate": sample_rate,
                "channels": 1,
                "samples": num_samples,
                "crc32": crc32,
            }
        ],
    }
