"""Konami ADPCM_MTAF container parser and audio decoder.

The module parses the ``MTAFSTRM`` container used by the mtafkit samples
and decodes the embedded Konami ``ADPCM_MTAF`` audio, aligned with the
native decoder (FFmpeg ``AV_CODEC_ID_ADPCM_MTAF``).

Packet layout (one packet per framed container packet)::

    packet = pair_block_0 pair_block_1 ... pair_block_{channels/2 - 1}

where every channel-pair block is::

    16-byte pair header | pair nibble data

The 16-byte pair header contains two channel states (little-endian)::

    +0  int16  predictor for the first channel of the pair
    +2  uint16 step index for the first channel (5-bit, 0..31)
    +4  int16  predictor for the second channel of the pair
    +6  uint16 step index for the second channel (5-bit, 0..31)
    +8  8 reserved bytes

The pair data holds two contiguous channel planes (first half = first
channel, second half = second channel).  Each plane is a byte stream of
packed 4-bit nibbles decoded **low nibble first**, with the IMA-style
quantiser driven by the 32-stage step table.  Decoded planes are finally
interleaved into signed 16-bit PCM frames.

Container framing::

    16-byte header ("MTAFSTRM", u16 rate, u8 channels, u8 flags,
    u32 packet_count) followed by ``packet_count`` framed packets, each a
    u32 little-endian byte length plus that many packet bytes, with no
    trailing bytes.
"""
from __future__ import annotations

import struct
import zlib

MTAFSTRM_MAGIC = b"MTAFSTRM"
CONTAINER_HEADER_SIZE = 16
PACKET_LENGTH_SIZE = 4
PAIR_HEADER_SIZE = 16

#: Channel counts supported by ADPCM_MTAF / the MTAFSTRM container.
SUPPORTED_CHANNELS = (2, 4, 6, 8)

#: The MTAF quantiser keeps a 5-bit step index (0..31) into this
#: 32-stage step/multiplier table.
MTAF_STEP_TABLE: tuple[int, ...] = (
    7, 8, 9, 10, 11, 12, 13, 14,
    16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66,
    73, 80, 88, 97, 107, 118, 130, 143,
)
MAX_STEP_INDEX = len(MTAF_STEP_TABLE) - 1

#: Step-index adjustment applied for each decoded 4-bit nibble.  Indexed
#: by the full nibble (bit 3 is the sign bit); the two halves duplicate
#: the magnitude updates exactly like the native IMA-derived decoder.
MTAF_INDEX_TABLE: tuple[int, ...] = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)


class MtafError(ValueError):
    """Raised when an MTAFSTRM stream or one of its packets is invalid."""


def _clip_s16(value: int) -> int:
    """Clip a sample to the signed 16-bit PCM range."""
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def _clamp_index(index: int) -> int:
    return max(0, min(MAX_STEP_INDEX, index))


def _expand_nibble(state: list[int], nibble: int) -> int:
    """Decode a single MTAF nibble.

    ``state`` is the mutable ``[predictor, step_index]`` channel state;
    the returned value is the clipped signed 16-bit predictor.
    """
    predictor, index = state
    step = MTAF_STEP_TABLE[index]

    magnitude = nibble & 0x0007
    # Native IMA-derived conversion: the 3-bit magnitude selects one of
    # the eight mid-tread multipliers (2*m + 1) / 8 of the step.
    difference = ((2 * magnitude + 1) * step) >> 3

    if nibble & 0x0008:
        predictor -= difference
    else:
        predictor += difference

    predictor = _clip_s16(predictor)
    index = _clamp_index(index + MTAF_INDEX_TABLE[nibble])

    state[0] = predictor
    state[1] = index
    return predictor


def _decode_packet(packet: bytes, channels: int) -> list[list[int]]:
    """Decode one framed packet.

    Returns one decoded sample list per channel (planar order).  The
    packet is validated against the per-pair block framing and raises
    :class:`MtafError` on truncated or misaligned data.
    """
    pairs = channels // 2
    header_bytes = PAIR_HEADER_SIZE * pairs
    total_data = len(packet) - header_bytes

    if total_data < 0:
        raise MtafError(
            f"packet of {len(packet)} bytes is smaller than the "
            f"{header_bytes}-byte channel-pair block headers"
        )
    if total_data % channels != 0:
        raise MtafError(
            "packet nibble data is not aligned to an equal plane per "
            f"channel (data={total_data}, channels={channels})"
        )

    # Bytes of nibble data per channel inside this packet.  Each pair
    # block carries two such planes, so every pair block has the same
    # stride: 16 header bytes + 2 * plane_bytes data bytes.
    plane_bytes = total_data // channels
    pair_data_len = plane_bytes * 2
    block_stride = PAIR_HEADER_SIZE + pair_data_len

    planes: list[list[int]] = [[] for _ in range(channels)]

    for pair in range(pairs):
        block_start = pair * block_stride
        header_end = block_start + PAIR_HEADER_SIZE
        if header_end > len(packet):
            raise MtafError("truncated channel-pair block header")
        header = packet[block_start:header_end]

        left_state = [
            struct.unpack_from("<h", header, 0)[0],
            _clamp_index(struct.unpack_from("<H", header, 2)[0]),
        ]
        right_state = [
            struct.unpack_from("<h", header, 4)[0],
            _clamp_index(struct.unpack_from("<H", header, 6)[0]),
        ]

        data_start = header_end
        data_end = data_start + pair_data_len
        if data_end > len(packet):
            raise MtafError("truncated channel-pair nibble data")
        pair_data = packet[data_start:data_end]

        # Planar blocking inside the pair: first half is the left
        # channel, second half the right channel.  Within each byte the
        # low nibble is decoded before the high nibble.
        pair_planes = (
            (pair * 2, left_state, pair_data[:plane_bytes]),
            (pair * 2 + 1, right_state, pair_data[plane_bytes:]),
        )
        for channel, state, plane in pair_planes:
            out = planes[channel]
            for byte in plane:
                out.append(_expand_nibble(state, byte & 0x0F))
                out.append(_expand_nibble(state, byte >> 4))

    return planes


def parse(data: bytes) -> dict:
    """Parse and decode an ``MTAFSTRM`` container.

    Returns a summary dict with the container parameters, the number of
    decoded samples per channel, duration, peak level, the first eight
    interleaved PCM samples and a CRC-32 of the interleaved little-endian
    int16 PCM output.  Raises :class:`MtafError` for any invalid header
    field, unsupported channel count/flags or truncated/misaligned
    packet framing, and for trailing bytes after the last packet.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise MtafError("input must be bytes")
    buf = bytes(data)

    if len(buf) < CONTAINER_HEADER_SIZE or buf[: len(MTAFSTRM_MAGIC)] != MTAFSTRM_MAGIC:
        raise MtafError("invalid MTAFSTRM header")

    sample_rate, channels, flags, packet_count = struct.unpack_from(
        "<HBBI", buf, 8
    )

    if sample_rate == 0:
        raise MtafError("invalid MTAF sample rate: 0")
    if channels not in SUPPORTED_CHANNELS:
        raise MtafError(
            f"unsupported MTAF channel count: {channels} "
            f"(supported: {', '.join(map(str, SUPPORTED_CHANNELS))})"
        )
    if flags != 0:
        raise MtafError(f"unsupported MTAF header flags: {flags}")

    channel_planes: list[list[int]] = [[] for _ in range(channels)]
    pos = CONTAINER_HEADER_SIZE

    for _ in range(packet_count):
        # u32 packet length prefix.
        if pos + PACKET_LENGTH_SIZE > len(buf):
            raise MtafError("truncated packet length prefix")
        packet_size = struct.unpack_from("<I", buf, pos)[0]
        pos += PACKET_LENGTH_SIZE

        if pos + packet_size > len(buf):
            raise MtafError(
                f"truncated packet payload: declares {packet_size} bytes "
                f"but only {len(buf) - pos} remain"
            )
        packet = buf[pos : pos + packet_size]
        pos += packet_size

        packet_planes = _decode_packet(packet, channels)
        for channel in range(channels):
            channel_planes[channel].extend(packet_planes[channel])

    if pos != len(buf):
        raise MtafError(
            f"trailing {len(buf) - pos} byte(s) after the last MTAF packet"
        )

    per_channel = len(channel_planes[0])
    if any(len(plane) != per_channel for plane in channel_planes):
        raise MtafError("decoded channel planes have inconsistent lengths")

    # Interleave the planar channel streams into PCM frames:
    # [ch0-s0, ch1-s0, ..., chN-1-s0, ch0-s1, ...].
    samples: list[int] = []
    if per_channel:
        samples = [0] * (channels * per_channel)
        for frame in range(per_channel):
            base = frame * channels
            for channel in range(channels):
                samples[base + channel] = channel_planes[channel][frame]

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""

    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_channel,
        "duration": round(per_channel / sample_rate, 6),
        "peak": max((abs(sample) for sample in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
