"""Ubisoft Rayman 2 (.apm) container and ADPCM_IMA_APM audio decoder (starter)."""
import struct
import zlib


class ApmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise ApmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 100:
        raise ApmError("truncated APM header")
    codec_tag, channels, sample_rate, _br, block_align, bps, extra_size = struct.unpack_from("<HHIHHHI", buf, 0)
    if codec_tag != 0x2000 or extra_size != 80 or channels not in (1, 2) or bps != 4:
        raise ApmError("invalid APM header")
    _file_size, data_size = struct.unpack_from("<II", buf, 24)
    # Baseline only parses the 20B format header without decoding ADPCM_IMA_APM samples.
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "data_size": data_size,
        "samples": 0,
        "peak": 0,
        "first_samples": [],
        "crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
