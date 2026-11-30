"""Nintendo AST (STRM/BLCK) audio container demuxer and decoder.

Native big-endian ``.ast`` streams store planar per-channel audio in a chain
of ``BLCK`` chunks.  This module follows the Nintendo AST specification
together with FFmpeg's ``libavformat/astdec.c`` demuxer and the
``ADPCM_AFC`` / ``PCM_S16BE_PLANAR`` decoders.
"""
import struct
import zlib

HEADER_MAGIC = b"STRM"
HEADER_SIZE = 64
HEADER_FORMAT = ">IHHHHIIIII"
BLOCK_MAGIC = b"BLCK"
BLOCK_HEADER_SIZE = 32
MAX_CHANNELS = 6

CODEC_ADPCM_AFC = 0
CODEC_PCM_S16BE_PLANAR = 1
CODEC_NAMES = {
    CODEC_ADPCM_AFC: "adpcm_afc",
    CODEC_PCM_S16BE_PLANAR: "pcm_s16be_planar",
}

# Encoded frame size in bytes per channel.  ADPCM_AFC packs a 4-bit
# scale/coefficient header plus eight data bytes into a 9-byte frame holding
# 16 samples; planar PCM stores one big-endian 16-bit sample per 2 bytes.
CODEC_FRAME_BYTES = {
    CODEC_ADPCM_AFC: 9,
    CODEC_PCM_S16BE_PLANAR: 2,
}

# Q11 predictor coefficients selected by the low nibble of an AFC frame
# header; the high nibble carries the delta shift.
AFC_COEFS = (
    (0, 0),
    (2048, 0),
    (0, 2048),
    (1024, 1024),
    (4096, -2048),
    (3584, -1536),
    (3072, -1024),
    (4608, -2560),
    (4200, -2248),
    (4800, -2300),
    (5120, -3072),
    (2048, -2048),
    (1024, -1024),
    (-1024, 1024),
    (-1024, 0),
    (-2048, 0),
)


class AstError(ValueError):
    pass


def _clip16(value):
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def _decode_afc_plane(plane, state):
    """Decode one planar ADPCM_AFC channel.

    ``state`` is a mutable ``[hist1, hist2]`` list shared by every block of
    the channel, because the predictor history carries across frames and
    blocks.  Trailing bytes that do not form a complete 9-byte frame are
    block padding and are ignored.
    """
    samples = []
    append = samples.append
    hist1, hist2 = state
    for offset in range(0, len(plane) - 8, CODEC_FRAME_BYTES[CODEC_ADPCM_AFC]):
        header = plane[offset]
        shift = header >> 4
        coef1, coef2 = AFC_COEFS[header & 0x0F]
        for byte in plane[offset + 1 : offset + 9]:
            for nibble in (byte >> 4, byte & 0x0F):
                delta = nibble - 16 if nibble & 0x08 else nibble
                sample = (delta << shift) + ((coef1 * hist1 + coef2 * hist2) >> 11)
                sample = _clip16(sample)
                append(sample)
                hist2, hist1 = hist1, sample
    state[0], state[1] = hist1, hist2
    return samples


def _decode_pcm_plane(plane):
    """Decode one planar 16-bit big-endian PCM channel."""
    count = len(plane) // CODEC_FRAME_BYTES[CODEC_PCM_S16BE_PLANAR]
    if count == 0:
        return []
    return list(struct.unpack_from(f">{count}h", plane))


def _parse_header(buf):
    if len(buf) < HEADER_SIZE or buf[:4] != HEADER_MAGIC:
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
    ) = struct.unpack_from(HEADER_FORMAT, buf, 4)

    if codec_id not in CODEC_NAMES:
        raise AstError(f"unsupported AST codec {codec_id}")
    if bit_depth != 16:
        raise AstError(f"unsupported AST bit depth {bit_depth}")
    if not 1 <= channels <= MAX_CHANNELS:
        raise AstError(f"invalid AST channel count {channels}")
    if sample_rate == 0:
        raise AstError("invalid AST sample rate")

    if first_block_size % CODEC_FRAME_BYTES[codec_id]:
        raise AstError(f"unaligned AST first block size {first_block_size}")

    if loop_start < 0 or loop_start > loop_end or loop_end > total_samples:
        raise AstError(
            f"invalid AST loop bounds {loop_start}..{loop_end} "
            f"for {total_samples} samples"
        )
    if loop_flag and loop_start >= loop_end:
        raise AstError(f"empty AST loop region {loop_start}..{loop_end}")

    body_available = len(buf) - HEADER_SIZE
    if body_available < body_size:
        raise AstError(
            f"truncated AST body ({body_available} of {body_size} bytes)"
        )
    if body_available > body_size:
        raise AstError(
            f"AST body size mismatch (header {body_size}, "
            f"file {body_available})"
        )

    return {
        "body_size": body_size,
        "codec_id": codec_id,
        "bit_depth": bit_depth,
        "channels": channels,
        "loop_flag": loop_flag,
        "sample_rate": sample_rate,
        "total_samples": total_samples,
        "loop_start": loop_start,
        "loop_end": loop_end,
        "first_block_size": first_block_size,
    }


def _demux_blocks(buf, channels, codec_id, body_size):
    """Walk the ``BLCK`` chain, appending each channel's planar payload."""
    frame_bytes = CODEC_FRAME_BYTES[codec_id]
    planes = [bytearray() for _ in range(channels)]
    frames = 0
    pos = HEADER_SIZE
    end = HEADER_SIZE + body_size

    while pos < end:
        if pos + BLOCK_HEADER_SIZE > end:
            raise AstError("truncated AST block header")
        if buf[pos : pos + 4] != BLOCK_MAGIC:
            raise AstError(f"unknown AST chunk {buf[pos : pos + 4]!r}")

        block_size = struct.unpack_from(">I", buf, pos + 4)[0]
        if block_size == 0:
            raise AstError("empty AST block")
        if block_size % frame_bytes:
            raise AstError(f"unaligned AST block size {block_size}")

        start = pos + BLOCK_HEADER_SIZE
        stop = start + block_size * channels
        if stop > end:
            raise AstError("truncated AST block payload")

        for channel in range(channels):
            offset = start + channel * block_size
            planes[channel] += buf[offset : offset + block_size]

        pos = stop
        frames += 1

    return planes, frames


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AstError("input must be bytes")
    buf = bytes(data)
    header = _parse_header(buf)

    codec_id = header["codec_id"]
    channels = header["channels"]
    total_samples = header["total_samples"]
    planes, frames = _demux_blocks(
        buf, channels, codec_id, header["body_size"]
    )

    if codec_id == CODEC_ADPCM_AFC:
        states = [[0, 0] for _ in range(channels)]
        decoded = [
            _decode_afc_plane(plane, states[channel])
            for channel, plane in enumerate(planes)
        ]
    else:
        decoded = [_decode_pcm_plane(plane) for plane in planes]

    available = min((len(channel) for channel in decoded), default=0)
    if available < total_samples:
        raise AstError(
            f"truncated AST audio payload ({available} of "
            f"{total_samples} samples per channel)"
        )

    interleaved = [
        decoded[channel][index]
        for index in range(total_samples)
        for channel in range(channels)
    ]

    if interleaved:
        pcm = struct.pack(f"<{len(interleaved)}h", *interleaved)
    else:
        pcm = b""
    crc_hex = f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}"
    codec_name = CODEC_NAMES[codec_id]

    return {
        "codec": codec_name,
        "channels": channels,
        "sample_rate": header["sample_rate"],
        "looped": header["loop_flag"] != 0,
        "loop_start": header["loop_start"],
        "loop_end": header["loop_end"],
        "first_block_size": header["first_block_size"],
        "frames": frames,
        "samples": total_samples,
        "duration": round(total_samples / header["sample_rate"], 6),
        "peak": max((abs(sample) for sample in interleaved), default=0),
        "first_samples": interleaved[:8],
        "crc32": crc_hex,
        "streams": [
            {
                "kind": "audio",
                "codec": codec_name,
                "sample_rate": header["sample_rate"],
                "channels": channels,
                "samples": total_samples,
                "blocks": frames,
                "crc32": crc_hex,
            }
        ],
    }
