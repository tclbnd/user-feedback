"""Argonaut Games ADPCM_ARGO container parser and audio decoder.

The container framing follows ``README.md`` (16-byte ``ARGOADPC`` header
plus length-prefixed packets).  The bitstream decoding matches FFmpeg's
``libavcodec/adpcm.c`` ``AV_CODEC_ID_ADPCM_ARGO`` implementation:

* each per-channel block is 17 bytes: a control byte plus 16 packed bytes
  (32 signed 4-bit nibbles, high nibble first);
* control byte: ``shift = control >> 4``, ``order = control & 1``;
* ``delta = sign_extend4(nibble) << shift``;
* order 0 predictor: ``out = clip16(prev + delta)``;
  order 1 predictor: ``out = clip16(2*prev - prev2 + delta)``;
* per-channel history persists across blocks and packets;
* stereo stores a contiguous 17-byte left block then a 17-byte right
  block per 34-byte container block, and PCM is emitted interleaved.
"""
import struct
import zlib

ARGO_CH_BLOCK_SIZE = 17
ARGO_BLOCK_SAMPLES = 32


class ArgoError(ValueError):
    pass


def _sign_ext4(val: int) -> int:
    val &= 0x0F
    return val - 16 if val >= 8 else val


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _expand_nibble(state: list[int], nibble: int, shift: int, flag: int) -> int:
    """Decode one nibble using the FFmpeg ADPCM_ARGO predictor semantics.

    ``state`` is ``[sample1, sample2]``, i.e. the previous and the
    twice-previous decoded 16-bit samples (``ADPCMChannelStatus`` fields).
    The control byte's low bit (``flag``) selects the predictor order:

    * ``flag == 0``: first order  ``out = prev + delta``
    * ``flag == 1``: second order ``out = 2*prev - prev2 + delta``

    ``delta`` is the sign-extended 4-bit nibble shifted left by the
    control byte's high nibble.  The result is clipped to signed 16-bit
    and the history is advanced.
    """
    delta = _sign_ext4(nibble) << shift
    if flag:
        sample = delta + (2 * state[0] - state[1])
    else:
        sample = delta + state[0]
    out = _clip_s16(sample)
    state[1] = state[0]
    state[0] = out
    return out


def _decode_channel_block(chunk: bytes, state: list[int]) -> list[int]:
    """Decode one contiguous 17-byte per-channel ARGO block.

    Layout: one control byte (``shift = ctrl >> 4``,
    ``order_flag = ctrl & 1``) followed by 16 packed bytes holding 32
    nibbles.  The high nibble of each byte is decoded before the low one,
    matching ``libavcodec/adpcm.c`` (``nibble[2] = {byte >> 4, byte & 0xF}``).
    Returns the 32 decoded signed 16-bit samples for this channel and
    updates ``state`` in place so history spans blocks and packets.
    """
    if len(chunk) != ARGO_CH_BLOCK_SIZE:
        raise ArgoError("invalid ARGO channel block size")
    shift = chunk[0] >> 4
    flag = chunk[0] & 0x01
    samples: list[int] = []
    for byte in chunk[1 : ARGO_CH_BLOCK_SIZE + 1]:
        samples.append(_expand_nibble(state, byte >> 4, shift, flag))
        samples.append(_expand_nibble(state, byte & 0x0F, shift, flag))
    return samples


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise ArgoError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"ARGOADPC":
        raise ArgoError("invalid ARGOADPC header")

    sample_rate, channels, flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise ArgoError("invalid ARGO parameters: sample rate must be > 0")
    if channels not in (1, 2):
        raise ArgoError(f"invalid ARGO parameters: unsupported channel count {channels}")
    if flags != 0:
        raise ArgoError("invalid ARGO parameters: reserved flags byte must be 0")

    block_align = ARGO_CH_BLOCK_SIZE * channels
    # One predictor state per channel, created once: FFmpeg keeps the
    # ADPCMChannelStatus history in the long-lived decoder context, so it
    # must survive every block AND every packet of the container.
    states = [[0, 0] for _ in range(channels)]

    pcm: list[int] = []
    total_blocks = 0
    pos = 16

    for packet_index in range(packet_count):
        if pos + 4 > len(buf):
            raise ArgoError(f"truncated packet length prefix at packet {packet_index}")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4

        if pkt_size % block_align != 0:
            raise ArgoError(
                f"packet {packet_index} size {pkt_size} is not a multiple of "
                f"{block_align} (17 * channels)"
            )
        if pos + pkt_size > len(buf):
            raise ArgoError(f"truncated packet payload at packet {packet_index}")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        nblocks = pkt_size // block_align
        total_blocks += nblocks
        for bidx in range(nblocks):
            base = bidx * block_align
            if channels == 1:
                pcm.extend(
                    _decode_channel_block(
                        pkt[base : base + ARGO_CH_BLOCK_SIZE], states[0]
                    )
                )
            else:
                # A stereo block is the contiguous left 17-byte channel
                # block immediately followed by the right 17-byte channel
                # block (not two control bytes plus interleaved data).
                left = _decode_channel_block(
                    pkt[base : base + ARGO_CH_BLOCK_SIZE], states[0]
                )
                right = _decode_channel_block(
                    pkt[base + ARGO_CH_BLOCK_SIZE : base + block_align],
                    states[1],
                )
                for i in range(ARGO_BLOCK_SAMPLES):
                    pcm.append(left[i])
                    pcm.append(right[i])

    if pos != len(buf):
        raise ArgoError(f"{len(buf) - pos} trailing byte(s) after the last packet")

    pcm_bytes = struct.pack(f"<{len(pcm)}h", *pcm) if pcm else b""
    per_ch = total_blocks * ARGO_BLOCK_SAMPLES
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "blocks": total_blocks,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(sample) for sample in pcm), default=0),
        "first_samples": pcm[:8],
        "crc32": f"{zlib.crc32(pcm_bytes) & 0xFFFFFFFF:08x}",
    }
