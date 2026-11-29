"""Activision Zork 8-bit ADPCM (ADPCM_ZORK) audio decoder."""
import struct
import zlib


class ZorkError(ValueError):
    pass


STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)

INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8)


def _decode_code(code: int, state: list) -> int:
    """Decode one ADPCM_ZORK byte for a single channel state.

    ``state`` is ``[predictor, step_index]``. The 7-bit magnitude uses the
    standard IMA mid-riser quantiser (implicit ``+1``) with seven fractional
    bits, and the high bit selects the sign.
    """
    predictor, step_index = state
    step = STEP_TABLE[step_index]
    mag = code & 0x7F
    diff = (step * (2 * mag + 1)) >> 7
    if code & 0x80:
        diff = -diff
    predictor = max(-32768, min(32767, predictor + diff))
    step_index = max(0, min(88, step_index + INDEX_TABLE[code & 7]))
    state[0] = predictor
    state[1] = step_index
    return predictor


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise ZorkError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:4] != b"ZORK":
        raise ZorkError("invalid ZORK container header")
    channels, reset_flag, sample_rate, num_packets = struct.unpack_from("<HHII", buf, 4)
    if channels not in (1, 2) or reset_flag not in (0, 1) or sample_rate == 0:
        raise ZorkError("invalid ZORK header parameters")

    pos = 16
    states = [[0, 0] for _ in range(channels)]
    samples = []
    for _ in range(num_packets):
        if pos + 4 > len(buf):
            raise ZorkError("truncated packet length header")
        plen = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if plen == 0:
            raise ZorkError("empty packet")
        if plen % channels != 0:
            raise ZorkError(
                "misaligned packet: payload size is not a multiple of channel count"
            )
        if pos + plen > len(buf):
            raise ZorkError("truncated packet payload")
        pkt = buf[pos : pos + plen]
        pos += plen

        if reset_flag:
            for st in states:
                st[0] = 0
                st[1] = 0

        for i, code in enumerate(pkt):
            st = states[i % channels]
            samples.append(_decode_code(code, st))

    if pos != len(buf):
        raise ZorkError("trailing bytes after final packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples)
    samples_per_ch = len(samples) // channels
    peak = max((abs(s) for s in samples), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": samples_per_ch,
        "duration": round(samples_per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
