"""LucasArts SMUSH VIMA variable-width IMA ADPCM container parser and decoder.

The codec matches FFmpeg's ``AV_CODEC_ID_ADPCM_VIMA`` (``libavcodec/vima.c``):
each packet carries an initial predictor (and, for stereo, an initial step
index per channel), followed by a single MSB-first bitstream whose samples are
read channel by channel.  The number of bits consumed per sample is selected
from the current step index; a nibble consisting entirely of set bits is an
escape code meaning "read the next 16 bits as a signed PCM sample directly".
"""
import struct
import zlib


class VimaError(ValueError):
    pass


# Standard IMA-ADPCM quantization step table (89 entries, indices 0..88).
STEP_TABLE = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    875, 962, 1058, 1164, 1280, 1408, 1549, 1704, 1874, 2061,
    2267, 2493, 2742, 3016, 3318, 3649, 4014, 4415, 4857, 5342,
    5876, 6463, 7109, 7820, 8602, 9462, 10408, 11449, 12594, 13854,
    15240, 16764, 18440, 20285, 22313, 24544, 27000, 29700, 32670,
]

# IMA-ADPCM step-index adjustment table.  VIMA nibbles may be wider than four
# bits, so the table is indexed with the low four bits (as in FFmpeg).
INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8,
               -1, -1, -1, -1, 2, 4, 6, 8)

MAX_STEP_INDEX = len(STEP_TABLE) - 1  # 88


def _bits_for_index(step_index: int) -> int:
    """Return the VIMA code width for a step index (FFmpeg get_vima)."""
    if step_index < 13:
        return 2
    if step_index < 28:
        return 3
    if step_index < 41:
        return 4
    if step_index < 54:
        return 5
    if step_index < 67:
        return 6
    if step_index < 78:
        return 7
    return 8


class _BitReader:
    """MSB-first bit reader over a bytes-like payload."""

    __slots__ = ("data", "bitpos", "nbits")

    def __init__(self, data: bytes):
        self.data = data
        self.bitpos = 0
        self.nbits = len(data) * 8

    def read(self, n: int) -> int:
        if n <= 0:
            raise VimaError("invalid bit read width")
        end = self.bitpos + n
        if end > self.nbits:
            raise VimaError("truncated VIMA bitstream")
        value = 0
        pos = self.bitpos
        data = self.data
        for _ in range(n):
            byte = data[pos >> 3]
            value = (value << 1) | ((byte >> (7 - (pos & 7))) & 1)
            pos += 1
        self.bitpos = pos
        return value


def _parse_packet_header(pkt: bytes, channels: int):
    """Parse a LucasArts VIMA packet header.

    Returns ``(samples, predictors, step_indices, payload_offset)``.
    """
    if len(pkt) < 5:
        raise VimaError("VIMA packet too short")

    samples = struct.unpack_from(">I", pkt, 0)[0]
    off = 4
    if samples == 0xFFFFFFFF:
        # Extended form: four padding bytes followed by the real count.
        if len(pkt) < 12:
            raise VimaError("VIMA extended packet header truncated")
        samples = struct.unpack_from(">I", pkt, 8)[0]
        off = 12

    if off >= len(pkt):
        raise VimaError("VIMA packet header truncated")
    stereo_flag = struct.unpack_from(">b", pkt, off)[0] < 0
    off += 1

    if stereo_flag:
        if channels != 2:
            raise VimaError("stereo VIMA packet in mono container")
        # Two (predictor s16be, step index u8) triples.
        if off + 6 > len(pkt):
            raise VimaError("stereo VIMA packet header truncated")
        predictor0 = struct.unpack_from(">h", pkt, off)[0]
        index0 = pkt[off + 2]
        predictor1 = struct.unpack_from(">h", pkt, off + 3)[0]
        index1 = pkt[off + 5]
        off += 6
        predictors = [predictor0, predictor1]
        step_indices = [
            min(MAX_STEP_INDEX, index0),
            min(MAX_STEP_INDEX, index1),
        ]
    else:
        if channels != 1:
            raise VimaError("mono VIMA packet in stereo container")
        # Mono: only the initial predictor is stored; the step index resets
        # to zero for every independently decoded packet.
        if off + 2 > len(pkt):
            raise VimaError("mono VIMA packet header truncated")
        predictor0 = struct.unpack_from(">h", pkt, off)[0]
        off += 2
        predictors = [predictor0]
        step_indices = [0]

    return samples, predictors, step_indices, off


def _decode_packet(pkt: bytes, channels: int) -> list:
    """Decode one raw LucasArts VIMA packet into interleaved int16 samples."""
    samples, predictors, step_indices, off = _parse_packet_header(pkt, channels)

    if samples == 0:
        if off != len(pkt):
            raise VimaError("trailing bytes after empty VIMA packet")
        return []

    reader = _BitReader(pkt[off:])
    current = list(predictors)
    indices = list(step_indices)
    # One output plane per channel, seeded with the stored predictor.
    planes = [[predictors[c]] for c in range(channels)]

    for _ in range(samples - 1):
        for ch in range(channels):
            step_index = indices[ch]
            width = _bits_for_index(step_index)
            nibble = reader.read(width)
            if nibble == (1 << width) - 1:
                # Escape: the next 16 bits are a raw signed PCM sample.  The
                # step index is deliberately left untouched.
                raw = reader.read(16)
                current[ch] = raw - 65536 if raw >= 32768 else raw
            else:
                sign = nibble >> (width - 1)
                magnitude = nibble & ((1 << (width - 1)) - 1)
                step = STEP_TABLE[step_index]
                delta = step >> 3
                for bit in range(width - 1):
                    if magnitude & (1 << bit):
                        delta += step >> bit
                if sign:
                    current[ch] -= delta
                else:
                    current[ch] += delta
                if current[ch] > 32767:
                    current[ch] = 32767
                elif current[ch] < -32768:
                    current[ch] = -32768
                next_index = step_index + INDEX_TABLE[nibble & 0x0F]
                if next_index < 0:
                    next_index = 0
                elif next_index > MAX_STEP_INDEX:
                    next_index = MAX_STEP_INDEX
                indices[ch] = next_index
            planes[ch].append(current[ch])

    # Reaching here means every declared sample was readable: the BitReader
    # raises VimaError as soon as a code or escape overruns the packet.  A
    # bitstream ends on an arbitrary bit boundary, so any leftover bits are
    # byte-alignment padding inside the declared ``pkt_size`` and are ignored
    # (the container separately rejects bytes outside the declared packets).

    # Interleave the per-channel planes into L/R ... L/R PCM frames.
    interleaved = [0] * (samples * channels)
    for ch in range(channels):
        interleaved[ch::channels] = planes[ch]
    return interleaved


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise VimaError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"VIMA0000":
        raise VimaError("invalid VIMA0000 header")

    sample_rate, channels, flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise VimaError("invalid sample rate")
    if channels not in (1, 2):
        raise VimaError("invalid channel count")
    if flags != 0:
        raise VimaError("non-zero reserved flags")

    pos = 16
    samples: list[int] = []
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise VimaError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_size == 0:
            raise VimaError("empty VIMA packet")
        if pos + pkt_size > len(buf):
            raise VimaError("truncated packet payload")
        pkt = buf[pos: pos + pkt_size]
        pos += pkt_size
        samples.extend(_decode_packet(pkt, channels))

    if pos != len(buf):
        raise VimaError("trailing bytes after last packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }

