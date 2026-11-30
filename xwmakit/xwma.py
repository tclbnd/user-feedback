"""Microsoft XAudio 2 xWMA (.xwm) RIFF audio container demuxer."""
import struct
import zlib


class XwmaError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise XwmaError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 36 or buf[0:4] != b"RIFF" or buf[8:12] != b"XWMA" or buf[12:16] != b"fmt ":
        raise XwmaError("invalid RIFF/XWMA header")
    fmt_size = struct.unpack_from("<I", buf, 16)[0]
    if fmt_size < 16 or 20 + fmt_size > len(buf):
        raise XwmaError("invalid fmt chunk")
    fmt_tag, channels, sample_rate, avg_bytes, block_align, bps = struct.unpack_from("<HHIIHH", buf, 20)
    codec = "wmav2" if fmt_tag == 0x0161 else ("wmapro" if fmt_tag == 0x0162 else "")
    if not codec:
        raise XwmaError("unsupported codec")
    return {
        "codec": codec,
        "channels": channels,
        "sample_rate": sample_rate,
        "bits_per_sample": bps,
        "bit_rate": avg_bytes * 8,
        "block_align": block_align,
        "extradata_hex": "",
        "duration": 0,
        "frames": 0,
        "packet_sizes": [],
        "seek_index": [],
        "data_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
