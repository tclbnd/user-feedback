"""Nintendo AST (STRM/BLCK) audio container demuxer."""
import struct
import zlib


class AstError(ValueError):
    pass


CODEC_NAMES = {
    0: "adpcm_afc",
    1: "pcm_s16be_planar",
}


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AstError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 64 or buf[:4] != b"STRM":
        raise AstError("invalid AST STRM header")

    (
        body_size,
        codec_id,
        bit_depth,
        channels,
        loop_flag,
        sample_rate,
        total_samples,
        loop_start,
        loop_end,
        first_block_size,
    ) = struct.unpack_from(">IHHHHIIIII", buf, 4)

    if codec_id not in CODEC_NAMES:
        raise AstError(f"unsupported AST codec {codec_id}")
    if bit_depth != 16 or channels == 0 or sample_rate == 0:
        raise AstError("invalid AST stream parameters")

    interleaved = []
    frames = 0
    pos = 64

    while pos + 32 <= len(buf) and buf[pos : pos + 4] == b"BLCK":
        block_size = struct.unpack_from(">I", buf, pos + 4)[0]
        pos += 32
        payload_len = block_size * channels
        if pos + payload_len > len(buf):
            break
        if codec_id == 1:
            cnt = payload_len // 2
            interleaved.extend(struct.unpack_from(f">{cnt}h", buf, pos))
        else:
            interleaved.extend([0] * ((block_size // 9) * 16 * channels))
        pos += payload_len
        frames += 1

    per_ch = len(interleaved) // channels if channels else 0
    pcm = struct.pack(f"<{len(interleaved)}h", *interleaved) if interleaved else b""
    crc_hex = f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}"
    codec_name = CODEC_NAMES[codec_id]

    return {
        "codec": codec_name,
        "channels": channels,
        "sample_rate": sample_rate,
        "looped": loop_flag != 0,
        "loop_start": loop_start,
        "loop_end": loop_end,
        "first_block_size": first_block_size,
        "frames": frames,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in interleaved), default=0),
        "first_samples": interleaved[:8],
        "crc32": crc_hex,
        "streams": [
            {
                "kind": "audio",
                "codec": codec_name,
                "sample_rate": sample_rate,
                "channels": channels,
                "samples": per_ch,
                "blocks": frames,
                "crc32": crc_hex,
            }
        ],
    }
