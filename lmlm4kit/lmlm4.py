"""Linux Media Labs MPEG-4 (.lmlm4) sector-aligned multimedia container demuxer."""
import struct
import zlib

HEADER_SIZE = 8
SECTOR_SIZE = 512
MAX_PACKET_SIZE = 1 << 20  # 1 MiB

_HEADER = struct.Struct(">HHI")

# Frame types used by the LMLM4 container.
VIDEO_FRAME_TYPES = {
    0: "keyframes",  # I-frame
    1: "p_frames",   # P-frame
    2: "b_frames",   # B-frame
}
AUDIO_FRAME_TYPE = 4


class Lmlm4Error(ValueError):
    pass


def _check_start_code(frame_type: int, payload: bytes) -> None:
    """Validate the codec sync/start code at the beginning of a packet."""
    if frame_type in VIDEO_FRAME_TYPES:
        # MPEG video elementary stream start code: 00 00 01.
        if len(payload) < 3 or payload[:3] != b"\x00\x00\x01":
            raise Lmlm4Error("missing MPEG video start code")
    elif frame_type == AUDIO_FRAME_TYPE:
        # MPEG audio frame sync is the 11-bit pattern 0xFFE0.
        if len(payload) < 2 or (payload[0] << 8 | payload[1]) & 0xFFE0 != 0xFFE0:
            raise Lmlm4Error("missing MPEG audio sync code")


def _crc32_hex(chunks: list) -> str:
    crc = 0
    for chunk in chunks:
        crc = zlib.crc32(chunk, crc)
    return f"{crc & 0xFFFFFFFF:08x}"


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Lmlm4Error("input must be bytes")
    buf = bytes(data)
    if not buf:
        raise Lmlm4Error("empty LMLM4 stream")
    if len(buf) < HEADER_SIZE:
        raise Lmlm4Error("truncated LMLM4 stream")

    channels = set()
    video_payloads = []
    audio_payloads = []
    keyframes = p_frames = b_frames = audio_frames = 0
    padding_bytes = 0
    video_seen = audio_seen = False

    offset = 0
    first_packet = True
    end_of_data = len(buf)
    while offset < end_of_data:
        if end_of_data - offset < HEADER_SIZE:
            raise Lmlm4Error("truncated LMLM4 packet header")

        channel, frame_type, packet_size = _HEADER.unpack_from(buf, offset)

        if frame_type not in VIDEO_FRAME_TYPES and frame_type != AUDIO_FRAME_TYPE:
            raise Lmlm4Error(f"invalid frame type: {frame_type}")
        if packet_size <= HEADER_SIZE or packet_size > MAX_PACKET_SIZE:
            raise Lmlm4Error(f"invalid packet size: {packet_size}")

        packet_end = offset + packet_size
        if packet_end > end_of_data:
            raise Lmlm4Error("truncated LMLM4 packet payload")

        payload = buf[offset + HEADER_SIZE:packet_end]

        if first_packet:
            _check_start_code(frame_type, payload)
            first_packet = False

        channels.add(channel)

        if frame_type == AUDIO_FRAME_TYPE:
            audio_seen = True
            audio_frames += 1
            audio_payloads.append(payload)
        else:
            video_seen = True
            if frame_type == 0:
                keyframes += 1
            elif frame_type == 1:
                p_frames += 1
            else:
                b_frames += 1
            video_payloads.append(payload)

        # Packets are padded with zero bytes up to the next 512-byte sector.
        next_offset = (packet_end + SECTOR_SIZE - 1) // SECTOR_SIZE * SECTOR_SIZE
        if next_offset > end_of_data:
            raise Lmlm4Error("truncated LMLM4 padding")
        padding_bytes += next_offset - packet_end

        offset = next_offset

    frames = keyframes + p_frames + b_frames
    return {
        "streams": int(video_seen) + int(audio_seen),
        "channels": sorted(channels),
        "frames": frames,
        "keyframes": keyframes,
        "p_frames": p_frames,
        "b_frames": b_frames,
        "audio_frames": audio_frames,
        "padding_bytes": padding_bytes,
        "video_bytes": sum(len(p) for p in video_payloads),
        "audio_bytes": sum(len(p) for p in audio_payloads),
        "video_crc32": _crc32_hex(video_payloads),
        "audio_crc32": _crc32_hex(audio_payloads),
    }
