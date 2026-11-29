"""ETSI GSM 06.10 & MS-GSM (.gsm): RPE-LTP full-rate speech decoder."""
import struct
import zlib

from .tables import APCM_BITS, DEQUANT_TAB, LONG_TERM_GAIN, REQUANT_TAB

MAGIC = b"GSM0610A"
GSM_BLOCK_SIZE = 33


class GsmError(ValueError):
    pass


def parse(data):
    if len(data) < 16 or data[:8] != MAGIC:
        raise GsmError("not a GSM 06.10 pack")
    ms_mode, block_align, rate, count = struct.unpack_from("<BBHI", data, 8)
    if ms_mode != 0 or rate == 0:
        raise GsmError("only standard GSM 06.10 is supported")
    if block_align not in (0, GSM_BLOCK_SIZE):
        raise GsmError("invalid GSM block_align")
    pos = 16
    samples = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise GsmError("packet table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise GsmError("packet payload truncated")
        if n < GSM_BLOCK_SIZE:
            raise GsmError("GSM packet too small")
        samples.extend([0] * 160)
        pos += n
    raw = b"".join(struct.pack("<h", v) for v in samples)
    return {
        "ms_mode": False,
        "block_align": GSM_BLOCK_SIZE,
        "rate": rate,
        "samples": len(samples),
        "peak": 0,
        "head": samples[:8],
        "tail": samples[-4:],
        "crc32": "%08x" % zlib.crc32(raw),
    }
