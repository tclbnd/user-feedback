"""AmuseGraphics ADPCM_AGM audio stream container parser.

The packet payloads are raw FFmpeg ``AV_CODEC_ID_ADPCM_AGM`` packets
(see ``libavcodec/adpcm.c``).  Each packet starts with per-channel 16-bit
little-endian predictor / step-index header words, followed by packed
4-bit ADPCM nibbles.  Every nibble is expanded with the AGM variant of the
IMA ADPCM adaptation rule.
"""
import struct
import zlib


class AgmError(ValueError):
    pass


# FFmpeg adpcm_agm_step_table: 132 hardcoded adaptation step values.
_STEP_TABLE = (
    888, 987, 1097, 1025,
    1354, 1505, 1672, 1858,
    2064, 2294, 2549, 2832,
    3147, 3497, 3885, 4317,
    4797, 5330, 5922, 6580,
    7312, 8124, 9027, 10030,
    11145, 12383, 13759, 15288,
    16987, 18874, 20971, 23301,
    25890, 28767, 31963, 35515,
    39461, 43845, 48717, 54130,
    60145, 66828, 74253, 82504,
    91671, 101856, 113174, 125749,
    139721, 155245, 172495, 191661,
    212956, 236618, 262909, 292121,
    324579, 360643, 400715, 445239,
    494710, 549678, 610753, 678615,
    754017, 837796, 930885, 1034316,
    1149240, 1276934, 1418815, 1576461,
    1751624, 1946249, 2162498, 2402776,
    2669751, 2966390, 3295989, 3662210,
    4069123, 4516164, 5017960, 5575511,
    6195012, 6883347, 7648163, 8497959,
    9442177, 10491308, 11657009, 12952232,
    14391369, 15990410, 17767122, 19741246,
    21934718, 24371909, 27079899, 30088777,
    33431974, 37146638, 41274042, 45860047,
    50955608, 56617342, 62908157, 69897953,
    77664392, 86293769, 95881965, 106535517,
    118372797, 131525330, 146139255, 162376950,
    180418834, 200465371, 222739301, 247488112,
    274986791, 305540879, 339489865, 377210962,
    419123291, 465692545, 517436161, 574929068,
    638810076, 709788973, 788654415, 876282683,
)

# FFmpeg adpcm_agm_index_table: step-index delta for each 4-bit nibble.
_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8,
                -1, -1, -1, -1, 2, 4, 6, 8)

_STEP_INDEX_MAX = len(_STEP_TABLE) - 1  # 131
_SAMPLE_MIN, _SAMPLE_MAX = -32768, 32767
_HEADER_SIZE = 16


def _clamp_sample(value):
    if value > _SAMPLE_MAX:
        return _SAMPLE_MAX
    if value < _SAMPLE_MIN:
        return _SAMPLE_MIN
    return value


def _clamp_index(value):
    if value > _STEP_INDEX_MAX:
        return _STEP_INDEX_MAX
    if value < 0:
        return 0
    return value


def _adpcm_agm_expand(nibble, predictor, step_index):
    """Reconstruct one signed 16-bit sample from a 4-bit AGM nibble.

    Mirrors ``adpcm_agm_expand()`` in FFmpeg: the bit-3 flag selects the
    sign, bits 2..0 weight the current adaptation step, and the step index
    is afterwards adapted through ``_INDEX_TABLE``.
    """
    step = _STEP_TABLE[step_index]
    diff = step >> 3
    if nibble & 4:
        diff += step
    if nibble & 2:
        diff += step >> 1
    if nibble & 1:
        diff += step >> 2
    if nibble & 8:
        diff = -diff

    predictor = _clamp_sample(predictor + diff)
    step_index = _clamp_index(step_index + _INDEX_TABLE[nibble & 0x0F])
    return predictor, step_index


def _decode_mono_packet(packet):
    """Decode a mono AV_CODEC_ID_ADPCM_AGM packet (FFmpeg layout).

    The four-byte header holds the signed 16-bit predictor and the
    (absolute, clamped) step index; packed nibble data follows at offset 4.
    """
    predictor, raw_index = struct.unpack_from("<hh", packet, 0)
    step_index = _clamp_index(abs(raw_index))
    nibble_data = packet[4:]

    samples = []
    for byte in nibble_data:
        predictor, step_index = _adpcm_agm_expand(byte & 0x0F,
                                                   predictor, step_index)
        samples.append(predictor)
        predictor, step_index = _adpcm_agm_expand(byte >> 4,
                                                   predictor, step_index)
        samples.append(predictor)
    return samples


def _decode_stereo_packet(packet):
    """Decode a stereo AV_CODEC_ID_ADPCM_AGM packet (FFmpeg layout)."""
    left_predictor, left_raw = struct.unpack_from("<hh", packet, 0)
    right_predictor, right_raw = struct.unpack_from("<hh", packet, 4)
    left_index = _clamp_index(abs(left_raw))
    right_index = _clamp_index(abs(right_raw))
    nibble_data = packet[8:]

    frame_count = len(nibble_data) // 2
    left, right = [], []
    for frame in range(frame_count):
        left_byte = nibble_data[2 * frame]
        right_byte = nibble_data[2 * frame + 1]

        left_predictor, left_index = _adpcm_agm_expand(
            left_byte & 0x0F, left_predictor, left_index)
        left.append(left_predictor)
        left_predictor, left_index = _adpcm_agm_expand(
            left_byte >> 4, left_predictor, left_index)
        left.append(left_predictor)

        right_predictor, right_index = _adpcm_agm_expand(
            right_byte & 0x0F, right_predictor, right_index)
        right.append(right_predictor)
        right_predictor, right_index = _adpcm_agm_expand(
            right_byte >> 4, right_predictor, right_index)
        right.append(right_predictor)

    interleaved = []
    for left_sample, right_sample in zip(left, right):
        interleaved.append(left_sample)
        interleaved.append(right_sample)
    return interleaved


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AgmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < _HEADER_SIZE or buf[:8] != b"AGMADPCM":
        raise AgmError("invalid AGMADPCM header")

    sample_rate, channels, reserved, packet_count = struct.unpack_from(
        "<HBBI", buf, 8)
    if sample_rate == 0:
        raise AgmError("invalid AGMADPCM parameters: zero sample rate")
    if channels not in (1, 2):
        raise AgmError("invalid AGMADPCM parameters: unsupported channels")
    if reserved != 0:
        raise AgmError("invalid AGMADPCM parameters: reserved byte must be 0")

    min_packet_size = 4 * channels
    pcm = []
    pos = _HEADER_SIZE
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise AgmError("truncated packet length")
        packet_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if packet_len < min_packet_size:
            raise AgmError("invalid packet payload: undersized packet")
        if pos + packet_len > len(buf):
            raise AgmError("invalid packet payload: truncated packet")
        packet = buf[pos:pos + packet_len]
        pos += packet_len

        if channels == 1:
            pcm.extend(_decode_mono_packet(packet))
        else:
            pcm.extend(_decode_stereo_packet(packet))

    if pos != len(buf):
        raise AgmError("trailing bytes after final packet")

    samples_per_channel = len(pcm) // channels
    if pcm:
        packed = struct.pack("<{}h".format(len(pcm)), *pcm)
        peak = max(abs(sample) for sample in pcm)
    else:
        packed = b""
        peak = 0

    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": samples_per_channel,
        "duration": round(samples_per_channel / sample_rate, 6),
        "peak": peak,
        "first_samples": pcm[:8],
        "crc32": "{:08x}".format(zlib.crc32(packed) & 0xFFFFFFFF),
    }
