"""Apple AIFF-C ima4 (ADPCM_IMA_QT) container parser and decoder."""
import struct
import zlib


class Ima4Error(ValueError):
    pass


# IMA ADPCM step table (89 entries).
_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

# IMA ADPCM index adjustment table indexed by nibble (0..15).
_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)

_PACKET_SIZE = 34          # bytes per ADPCM_IMA_QT packet
_SAMPLES_PER_PACKET = 64   # samples decoded per packet
_HEADER_SIZE = 28


def _read_rate(raw: bytes) -> int:
    """Decode an Apple 80-bit IEEE 754 extended float to an integer Hz rate.

    Rejects zero, negative, denormal, infinite and NaN values, and values
    that do not fit a positive 32-bit integer sample rate.
    """
    if len(raw) != 10:
        raise Ima4Error("invalid sample rate")
    se, mant = struct.unpack(">HQ", raw)
    sign = se >> 15
    exp = se & 0x7FFF
    if sign:
        raise Ima4Error("invalid sample rate")
    if exp == 0x7FFF:
        # Infinity or NaN.
        raise Ima4Error("invalid sample rate")
    if exp == 0:
        # Zero or denormal: not a usable positive rate.
        raise Ima4Error("invalid sample rate")
    if not (mant >> 63):
        # Normalised extended floats must have the integer bit set.
        raise Ima4Error("invalid sample rate")
    e = exp - 16383
    if e < 0 or e > 31:
        raise Ima4Error("invalid sample rate")
    rate = mant >> (63 - e)
    if rate <= 0 or rate > 0xFFFFFFFF:
        raise Ima4Error("invalid sample rate")
    return rate


def _decode_packet(packet: bytes, index: int):
    """Decode one 34-byte ADPCM_IMA_QT packet into 64 samples.

    Returns (samples, predictor, index) so the caller can carry the
    predictor state across packets of the same channel.
    """
    if len(packet) != _PACKET_SIZE:
        raise Ima4Error("misaligned packet payload")
    if not 0 <= index < len(_STEP_TABLE):
        raise Ima4Error("step index out of range")

    samples = [0] * _SAMPLES_PER_PACKET
    # The 9-bit predictor value from the packet header (sign-extended to
    # 16 bits) seeds the decoder state; all 64 samples come from the
    # 64 nibbles that follow.
    header = (packet[0] << 8) | (packet[1] & 0x80)
    predictor = header - 0x10000 if header & 0x8000 else header

    out = 0
    for pos in range(2, _PACKET_SIZE):
        byte = packet[pos]
        # QuickTime packs the first sample of each byte in the high nibble.
        for nibble in (byte >> 4, byte & 0x0F):
            step = _STEP_TABLE[index]
            diff = step >> 3
            if nibble & 1:
                diff += step >> 2
            if nibble & 2:
                diff += step >> 1
            if nibble & 4:
                diff += step
            if nibble & 8:
                predictor -= diff
            else:
                predictor += diff
            if predictor > 32767:
                predictor = 32767
            elif predictor < -32768:
                predictor = -32768
            index += _INDEX_TABLE[nibble]
            if index < 0:
                index = 0
            elif index > 88:
                index = 88
            samples[out] = predictor
            out += 1
    return samples, predictor, index


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Ima4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < _HEADER_SIZE or buf[:8] != b"IMA4QT00":
        raise Ima4Error("invalid IMA4QT00 header")

    channels = struct.unpack_from(">H", buf, 8)[0]
    if channels not in (1, 2):
        raise Ima4Error("invalid channel count")
    sample_rate = _read_rate(buf[10:20])
    packet_count, data_size = struct.unpack_from(">II", buf, 20)

    expected = packet_count * _PACKET_SIZE * channels
    if data_size != expected:
        raise Ima4Error("misaligned packet payload")
    if len(buf) < _HEADER_SIZE + data_size:
        raise Ima4Error("truncated payload")
    if len(buf) > _HEADER_SIZE + data_size:
        raise Ima4Error("trailing bytes after payload")

    per_ch = packet_count * _SAMPLES_PER_PACKET
    interleaved = [0] * (per_ch * channels)

    payload = memoryview(buf)[_HEADER_SIZE:]
    for ch in range(channels):
        predictor = 0
        index = 0
        for pkt in range(packet_count):
            off = (pkt * channels + ch) * _PACKET_SIZE
            packet = payload[off:off + _PACKET_SIZE]
            if len(packet) != _PACKET_SIZE:
                raise Ima4Error("truncated payload")
            pkt_index = packet[1] & 0x7F
            if pkt_index > 88:
                raise Ima4Error("step index out of range")
            # Per the QuickTime spec each packet re-seeds the predictor and
            # step index from its header; the decoder threads the resulting
            # state through the packet and hands it to the next block.
            index = pkt_index
            samples, predictor, index = _decode_packet(bytes(packet), index)
            base = pkt * _SAMPLES_PER_PACKET * channels
            stop = base + _SAMPLES_PER_PACKET * channels
            interleaved[base + ch:stop:channels] = samples

    pcm = struct.pack("<%dh" % len(interleaved), *interleaved) if interleaved else b""
    peak = max((abs(s) for s in interleaved), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": interleaved[:8],
        "crc32": "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
    }
