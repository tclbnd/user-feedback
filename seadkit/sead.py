"""Electronic Arts ADPCM_IMA_EA_SEAD audio stream parser and decoder."""
import struct
import zlib


class SeadError(ValueError):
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
    """One ADPCM_IMA_EA_SEAD nibble, matching FFmpeg
    adpcm_ima_ea_sead_expand_nibble() in libavcodec/adpcm.c.

    ``st`` is the persistent channel state ``[predictor, step_index]``;
    it is updated in place and must survive across packets for the whole
    stream, exactly like FFmpeg's ADPCMChannelStatus in AVCodecContext priv
    data (only the decoder init resets it to zero).
    """
    nibble &= 0x0F
    step = STEP_TABLE[st[1]]
    idx = max(0, min(88, st[1] + INDEX_TABLE[nibble]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def _decode_packet(pkt: bytes, channels: int, states: list, out: list) -> None:
    """Decode one headerless FFmpeg ADPCM_IMA_EA_SEAD packet.

    For stereo the packet is split in half: the first half carries the
    left channel bytes and the second half the right channel bytes.
    Each byte yields its low nibble first, then its high nibble, and the
    two channels are interleaved frame-by-frame ([L0, R0, L1, R1, ...]),
    matching adpcm_decode_frame()'s AV_CODEC_ID_ADPCM_IMA_EA_SEAD branch.
    """
    if channels == 2:
        half = len(pkt) // 2
        for i in range(half):
            left = pkt[i]
            right = pkt[half + i]
            out.append(_expand(states[0], left & 0x0F))
            out.append(_expand(states[1], right & 0x0F))
            out.append(_expand(states[0], left >> 4))
            out.append(_expand(states[1], right >> 4))
    else:
        for b in pkt:
            out.append(_expand(states[0], b & 0x0F))
            out.append(_expand(states[0], b >> 4))


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SeadError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"SEADADPC":
        raise SeadError("invalid SEADADPC header")

    sample_rate, channels, reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise SeadError("invalid SEAD parameters: sample rate must be non-zero")
    if channels not in (1, 2):
        raise SeadError("invalid SEAD parameters: channels must be 1 or 2")
    if reserved != 0:
        raise SeadError("invalid SEAD parameters: reserved byte must be zero")

    samples = []
    per_ch_total = 0
    pos = 16

    # FFmpeg creates the channel states once in the decoder init and keeps
    # predictor/step_index running across every decoded packet; resetting
    # them per packet would inject a regular jump at each packet boundary.
    states = [[0, 0], [0, 0]]

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise SeadError("truncated packet length")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len == 0:
            raise SeadError("empty packet")
        if pos + pkt_len > len(buf):
            raise SeadError("truncated packet payload")
        if channels == 2 and pkt_len % 2 != 0:
            # FFmpeg indexes pkt[half + i] for every left-half byte, so an
            # odd length cannot be split into matched L/R byte pairs.
            raise SeadError("stereo packet length must be even")
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        _decode_packet(pkt, channels, states, samples)
        per_ch_total += pkt_len * 2 // channels

    if pos != len(buf):
        raise SeadError("trailing bytes after final packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch_total,
        "duration": round(per_ch_total / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
