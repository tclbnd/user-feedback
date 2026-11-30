"""Cunning Developments planar 4-bit ADPCM (ADPCM_IMA_CUNNING) decoder.

A ``.cung`` stream is a 16-byte little-endian header followed by
``num_packets`` self describing packets.  Every packet carries one
4-byte IMA-ADPCM state header per channel (initial predictor, step
index and a reserved byte) followed by planar, low-nibble-first,
4-bit ADPCM payloads.  When ``reset_per_packet`` is clear the codec
state (predictor + step index) is carried across packet boundaries;
otherwise every packet restarts from its own embedded state header.
"""
import struct
import zlib

#: Canonical IMA-ADPCM quantizer step table (89 entries).
STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 27, 30, 33, 36, 40, 44,
    49, 54, 59, 65, 72, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    875, 962, 1060, 1166, 1282, 1411, 1552, 1707, 1876, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

#: Canonical IMA-ADPCM step-index adjustment table, indexed by nibble.
INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)

_MAX_INDEX = len(STEP_TABLE) - 1  # 88
_HEADER_SIZE = 16
_STATE_SIZE = 4  # per channel: int16 predictor, u8 index, u8 reserved


class CunningError(ValueError):
    pass


def _decode_nibble(nibble, predictor, index):
    """Decode one 4-bit IMA-ADPCM sample, returning ``(predictor, index)``."""
    step = STEP_TABLE[index]
    # Reconstruct the magnitude using the 3 magnitude bits.
    diff = step >> 3
    if nibble & 0x1:
        diff += step >> 2
    if nibble & 0x2:
        diff += step >> 1
    if nibble & 0x4:
        diff += step
    if nibble & 0x8:
        predictor -= diff
    else:
        predictor += diff
    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768

    index += INDEX_TABLE[nibble]
    if index < 0:
        index = 0
    elif index > _MAX_INDEX:
        index = _MAX_INDEX
    return predictor, index


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CunningError("input must be bytes")
    buf = bytes(data)
    if len(buf) < _HEADER_SIZE or buf[:4] != b"CUNG":
        raise CunningError("invalid CUNG container header")

    channels, reset_flag, sample_rate, num_packets = struct.unpack_from("<HHII", buf, 4)
    if channels not in (1, 2):
        raise CunningError("invalid CUNG channel count")
    if reset_flag not in (0, 1):
        raise CunningError("invalid reset_per_packet flag")
    if sample_rate == 0:
        raise CunningError("invalid CUNG sample rate")

    # One live (predictor, index) state per channel for packet continuation.
    predictors = [0] * channels
    indices = [0] * channels
    # Planar decoded samples, one list per channel.
    channel_pcm = [[] for _ in range(channels)]

    offset = _HEADER_SIZE
    for packet_no in range(num_packets):
        # Every packet is prefixed with its little-endian u32 length.
        if offset + 4 > len(buf):
            raise CunningError("truncated CUNG packet length prefix")
        pkt_len = struct.unpack_from("<I", buf, offset)[0]
        offset += 4
        if pkt_len < _STATE_SIZE * channels or pkt_len % channels != 0:
            raise CunningError("misaligned CUNG packet payload")
        if offset + pkt_len > len(buf):
            raise CunningError("truncated CUNG packet payload")
        packet = buf[offset:offset + pkt_len]
        offset += pkt_len

        sub_len = pkt_len // channels
        for channel in range(channels):
            sub = packet[channel * sub_len:(channel + 1) * sub_len]
            header_predictor, header_index, _reserved = struct.unpack_from("<hBB", sub, 0)
            # Defensive: out-of-range indices embedded in the stream clamp
            # to the legal IMA range instead of indexing out of bounds.
            header_index = max(0, min(_MAX_INDEX, header_index))

            if packet_no == 0 or reset_flag:
                predictor, index = header_predictor, header_index
            else:
                predictor, index = predictors[channel], indices[channel]

            # Low nibble of every byte precedes the high nibble.
            for byte in sub[_STATE_SIZE:]:
                predictor, index = _decode_nibble(byte & 0x0F, predictor, index)
                channel_pcm[channel].append(predictor)
                predictor, index = _decode_nibble(byte >> 4, predictor, index)
                channel_pcm[channel].append(predictor)

            predictors[channel], indices[channel] = predictor, index

    # Any leftover bytes after the declared packets are illegal.
    if offset != len(buf):
        raise CunningError("trailing bytes after CUNG stream")

    samples = len(channel_pcm[0])
    # All planar channels must have produced the same number of samples.
    if any(len(chan) != samples for chan in channel_pcm):
        raise CunningError("unbalanced planar CUNG channels")

    interleaved = []
    peak = 0
    for sample_no in range(samples):
        for channel in range(channels):
            value = channel_pcm[channel][sample_no]
            interleaved.append(value)
            if abs(value) > peak:
                peak = abs(value)

    pcm_bytes = struct.pack("<%dh" % len(interleaved), *interleaved)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": samples,
        "duration": round(samples / sample_rate, 6),
        "peak": peak,
        "first_samples": interleaved[:8],
        "crc32": f"{zlib.crc32(pcm_bytes) & 0xFFFFFFFF:08x}",
    }
