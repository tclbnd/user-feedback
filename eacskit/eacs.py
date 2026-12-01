"""Electronic Arts ADPCM_IMA_EA_EACS audio stream parser and decoder."""
import struct
import zlib

MAGIC = b"EACSADPC"
HEADER_SIZE = 16
MAX_STEP_INDEX = 88
MIN_PREDICTOR = -32768
MAX_PREDICTOR = 32767


class EacsError(ValueError):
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

INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


def _expand(st: list, nibble: int) -> int:
    nibble &= 0x0F
    step = STEP_TABLE[st[1]]
    idx = max(0, min(88, st[1] + INDEX_TABLE[nibble]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def _load_mono_state(pkt: bytes) -> tuple:
    coded, step_idx, predictor = struct.unpack_from("<iii", pkt, 0)
    if not 0 <= step_idx <= MAX_STEP_INDEX:
        raise EacsError("invalid initial step index")
    if not MIN_PREDICTOR <= predictor <= MAX_PREDICTOR:
        raise EacsError("invalid initial predictor")
    return coded, [predictor, step_idx]


def _load_stereo_state(pkt: bytes) -> tuple:
    coded, step_l, step_r, pred_l, pred_r = struct.unpack_from("<5i", pkt, 0)
    if not 0 <= step_l <= MAX_STEP_INDEX or not 0 <= step_r <= MAX_STEP_INDEX:
        raise EacsError("invalid initial step index")
    if not (MIN_PREDICTOR <= pred_l <= MAX_PREDICTOR
            and MIN_PREDICTOR <= pred_r <= MAX_PREDICTOR):
        raise EacsError("invalid initial predictor")
    return coded, [pred_l, step_l], [pred_r, step_r]


def _decode_mono_packet(pkt: bytes) -> list:
    """Decode one mono packet, trimmed to its declared valid sample count."""
    coded, state = _load_mono_state(pkt)
    capacity = (len(pkt) - 12) * 2
    if not 1 <= coded <= capacity:
        raise EacsError("invalid packet sample count")
    decoded = []
    for byte in pkt[12:]:
        decoded.append(_expand(state, byte >> 4))
        if len(decoded) == coded:
            break
        decoded.append(_expand(state, byte & 0x0F))
        if len(decoded) == coded:
            break
    return decoded


def _decode_stereo_packet(pkt: bytes) -> list:
    """Decode one stereo packet into interleaved L/R frame samples."""
    coded, state_l, state_r = _load_stereo_state(pkt)
    capacity = len(pkt) - 20
    if not 1 <= coded <= capacity:
        raise EacsError("invalid packet sample count")
    decoded = []
    for frame, byte in enumerate(pkt[20:]):
        if frame == coded:
            break
        decoded.append(_expand(state_l, byte >> 4))
        decoded.append(_expand(state_r, byte & 0x0F))
    return decoded


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise EacsError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise EacsError("invalid EACSADPC header")

    sample_rate, channels, reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise EacsError("zero sample rate")
    if channels not in (1, 2):
        raise EacsError("unsupported channel count")
    if reserved != 0:
        raise EacsError("non-zero reserved byte")

    decode_packet = _decode_mono_packet if channels == 1 else _decode_stereo_packet
    header_len = 4 + 8 * channels

    samples = []
    per_channel_total = 0
    pos = HEADER_SIZE

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise EacsError("truncated packet length prefix")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len < header_len:
            raise EacsError("undersized packet")
        if pos + pkt_len > len(buf):
            raise EacsError("truncated packet body")
        pkt = buf[pos:pos + pkt_len]
        pos += pkt_len

        decoded = decode_packet(pkt)
        samples.extend(decoded)
        per_channel_total += len(decoded) // channels

    if pos != len(buf):
        raise EacsError("trailing bytes after final packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_channel_total,
        "duration": round(per_channel_total / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
