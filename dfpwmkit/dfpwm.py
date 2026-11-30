"""DFPWM1a (.dfpwm): 1-bit adaptive audio stream decoder."""
import struct
import zlib

MAGIC = b"DFPWM001"


class DfpwmError(ValueError):
    pass


def parse(data):
    if len(data) < 16 or data[:8] != MAGIC:
        raise DfpwmError("not a DFPWM1a pack")
    rate, channels, reserved, count = struct.unpack_from("<HBBI", data, 8)
    if rate == 0 or channels == 0 or reserved != 0:
        raise DfpwmError("invalid DFPWM1a header")
    if channels != 1:
        raise DfpwmError("multi-channel DFPWM is not supported")
    pos = 16
    pcm = bytearray()
    for _ in range(count):
        if pos + 4 > len(data):
            raise DfpwmError("packet table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise DfpwmError("packet payload truncated")
        if n == 0:
            raise DfpwmError("empty packet")
        for byte in data[pos:pos + n]:
            for bit in range(7, -1, -1):
                pcm.append(255 if ((byte >> bit) & 1) else 0)
        pos += n
    return {
        "rate": rate,
        "channels": channels,
        "samples_per_channel": len(pcm) // channels,
        "bytes": len(pcm),
        "head": list(pcm[:8]),
        "tail": list(pcm[-4:]),
        "crc32": "%08x" % zlib.crc32(pcm),
    }
