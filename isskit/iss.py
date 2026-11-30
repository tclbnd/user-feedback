"""Funcom ISS container demuxer and ADPCM_IMA_ISS audio decoder.

The bitstream handling follows FFmpeg's ``libavformat/iss.c`` demuxer together
with the ``AV_CODEC_ID_ADPCM_IMA_ISS`` branch of ``libavcodec/adpcm.c``:

* The ASCII header carries ten space separated tokens; everything after them is
  the packet payload, split into fixed ``packet_size`` packets.
* Every packet starts with ``4 * channels`` bytes of decoder state: a
  little-endian 16-bit predictor followed by a step index whose low byte is
  sign extended (``sign_extend(AV_RL16(src + 2), 8)``).  The fourth byte of
  each entry is reserved.  FFmpeg decodes each packet as an independent
  decoder call, so the state is re-read from the packet header every time.
* The rest of the packet is packed 4-bit IMA ADPCM.  Mono packets hold two
  successive samples per byte (low nibble first, then high nibble); stereo
  packets hold one frame per byte with channel 0 in the low nibble and
  channel 1 in the high nibble.

``parse(data)`` returns the stream metadata described in ``README.md``.
"""
import re
import struct
import sys
import zlib
from array import array

SIGNATURE = b"IMA_ADPCM_Sound"
SIGNATURE_TEXT = "IMA_ADPCM_Sound"
BASE_SAMPLE_RATE = 44100
HEADER_TOKENS = 10
STATE_BYTES = 4
MAX_STEP_INDEX = 88
_INT_TOKEN = re.compile(r"[+-]?[0-9]+\Z")


class IssError(ValueError):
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


def _expand(state: list, nibble: int) -> int:
    """Expand one 4-bit IMA nibble, mutating ``state = [predictor, step_index]``."""
    step = STEP_TABLE[state[1]]
    delta = ((2 * (nibble & 0x07) + 1) * step) >> 3
    pred = state[0] - delta if nibble & 0x08 else state[0] + delta
    pred = max(-32768, min(32767, pred))
    state[0] = pred
    state[1] = max(0, min(MAX_STEP_INDEX, state[1] + INDEX_TABLE[nibble & 0x0F]))
    return pred


def _sign_extend(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def _split_header(buf: bytes):
    """Split the ASCII header into its ten tokens plus the packet payload."""
    if not buf.startswith(SIGNATURE):
        raise IssError("invalid ISS signature")

    parts = buf.split(b" ", HEADER_TOKENS)
    if len(parts) != HEADER_TOKENS + 1:
        raise IssError("incomplete ISS header")

    tokens = []
    for raw in parts[:-1]:
        try:
            tokens.append(raw.decode("ascii"))
        except UnicodeDecodeError:
            raise IssError("non-ASCII token in ISS header") from None
    if tokens[0] != SIGNATURE_TEXT:
        raise IssError("invalid ISS signature")

    return tokens, parts[-1]


def _header_int(tokens, index, name):
    token = tokens[index]
    if not _INT_TOKEN.fullmatch(token):
        raise IssError(f"invalid {name} in ISS header: {token!r}")
    return int(token, 10)


def _read_states(payload, offset, channels, packet):
    """Read one packet's per-channel predictor/step-index state block."""
    states = []
    for channel in range(channels):
        pos = offset + STATE_BYTES * channel
        predictor = struct.unpack_from("<h", payload, pos)[0]
        step_index = _sign_extend(struct.unpack_from("<H", payload, pos + 2)[0], 8)
        if not 0 <= step_index <= MAX_STEP_INDEX:
            raise IssError(
                f"invalid step index {step_index} in packet {packet} channel {channel}"
            )
        states.append([predictor, step_index])
    return states


def _decode_packet(body, channels, states):
    """Expand one packet body into interleaved PCM samples."""
    if channels == 1:
        state = states[0]
        for byte in body:
            yield _expand(state, byte & 0x0F)
            yield _expand(state, byte >> 4)
    else:
        left, right = states
        for byte in body:
            yield _expand(left, byte & 0x0F)
            yield _expand(right, byte >> 4)


def _pack_pcm_le(samples):
    """Serialise interleaved samples as little-endian signed 16-bit PCM."""
    if not samples:
        return b""
    if array("h").itemsize != 2:  # pragma: no cover - exotic platforms
        return struct.pack(f"<{len(samples)}h", *samples)
    pcm = array("h", samples)
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise IssError("input must be bytes")
    tokens, payload = _split_header(bytes(data))

    packet_size = _header_int(tokens, 1, "packet size")
    file_id = tokens[2]
    _header_int(tokens, 3, "output size")
    stereo_flag = _header_int(tokens, 4, "stereo flag")
    rate_divisor = _header_int(tokens, 6, "rate divisor")
    version_id = tokens[8]
    data_size = _header_int(tokens, 9, "data size")

    if stereo_flag not in (0, 1):
        raise IssError(f"invalid stereo flag: {stereo_flag}")
    channels = 2 if stereo_flag else 1

    if rate_divisor <= 0 or rate_divisor > BASE_SAMPLE_RATE:
        raise IssError(f"invalid rate divisor: {rate_divisor}")
    sample_rate = BASE_SAMPLE_RATE // rate_divisor

    if packet_size <= 0:
        raise IssError(f"invalid packet size: {packet_size}")
    state_bytes = STATE_BYTES * channels
    if packet_size <= state_bytes:
        raise IssError(
            f"packet size {packet_size} leaves no payload after "
            f"{state_bytes} byte(s) of channel state"
        )

    if len(payload) != data_size:
        raise IssError(
            f"payload length mismatch: header declares {data_size} byte(s), "
            f"payload holds {len(payload)}"
        )
    if len(payload) % packet_size:
        raise IssError(
            f"unaligned payload: {len(payload)} byte(s) is not a multiple of "
            f"packet size {packet_size}"
        )

    packets = len(payload) // packet_size
    samples = array("h")
    for packet in range(packets):
        offset = packet * packet_size
        states = _read_states(payload, offset, channels, packet)
        body = payload[offset + state_bytes:(packet + 1) * packet_size]
        samples.extend(_decode_packet(body, channels, states))

    if len(samples) % channels:
        raise IssError(
            f"decoded {len(samples)} sample(s), not divisible into "
            f"{channels} channel(s)"
        )
    per_ch = len(samples) // channels
    peak = max((abs(sample) for sample in samples), default=0)
    first_samples = list(samples[:8])

    # CRC-32 is taken over interleaved little-endian signed 16-bit PCM.
    pcm = _pack_pcm_le(samples)

    return {
        "file_id": file_id,
        "version_id": version_id,
        "channels": channels,
        "sample_rate": sample_rate,
        "packet_size": packet_size,
        "packets": packets,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": first_samples,
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
