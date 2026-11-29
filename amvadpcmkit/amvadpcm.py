"""AMV portable player IMA ADPCM (ADPCM_IMA_AMV) mono audio decoder.

Container (``.amva``) framing::

    0..3   b"AMVA" magic
    4..7   sample_rate (u32 LE)
    8..11  num_packets (u32 LE)
    then   num_packets times:
               pkt_len (u32 LE)
               raw ADPCM_IMA_AMV packet of pkt_len bytes

Each raw ADPCM packet carries an 8-byte state header followed by nibble-packed
IMA ADPCM samples (low nibble of each byte first, matching FFmpeg)::

    0..1   initial predictor (s16 LE)
    2      step index (0..88)
    3      reserved (isolated, never read)
    4..5   coded sample count (u16 LE)
    6..7   reserved (isolated, never read)
    8..    ceil(coded_samples / 2) data bytes (one nibble per sample)

Each data byte packs two samples; the low nibble is decoded before the high
nibble, with the unused nibble of the final byte (odd sample counts) ignored.
"""
import struct
import zlib

_CONTAINER_HEADER_SIZE = 12
_PACKET_HEADER_SIZE = 8
_MAX_STEP_INDEX = 88
# FFmpeg ADPCM_IMA_AMV caps the number of samples decoded from one packet.
AMV_MAX_SAMPLES = 32768

# IMA-ADPCM quantizer step table (89 entries).
IMA_STEP_TABLE = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
    598, 659, 724, 796, 875, 962, 1058, 1164, 1280, 1408, 1548, 1703,
    1873, 2060, 2266, 2493, 2742, 3017, 3319, 3651, 4016, 4418, 4860, 5346,
    5881, 6470, 7117, 7829, 8612, 9473, 10420, 11462, 12608, 13869, 15256,
    16783, 18461, 20308, 22339, 24573, 27030, 29733, 32767,
]

# Step-index adjustment applied after each nibble.
IMA_INDEX_TABLE = [
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
]


class AmvAdpcmError(ValueError):
    """Raised when an AMVA container or an ADPCM packet cannot be decoded."""


def _clip_int16(value: int) -> int:
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def decode_packet(packet: bytes) -> list:
    """Decode one raw ``ADPCM_IMA_AMV`` packet into signed 16-bit PCM samples.

    Every packet re-initialises its own IMA state from its header; decoder
    state is never carried across packet boundaries.
    """
    if not isinstance(packet, (bytes, bytearray)):
        raise AmvAdpcmError("packet data must be bytes")
    packet = bytes(packet)
    if len(packet) < _PACKET_HEADER_SIZE:
        raise AmvAdpcmError(
            "short ADPCM packet: need %d header bytes, got %d"
            % (_PACKET_HEADER_SIZE, len(packet))
        )

    # Per-packet state initialisation. Reserved bytes are deliberately skipped.
    predictor = struct.unpack_from("<h", packet, 0)[0]
    step_index = packet[2]
    coded_samples = struct.unpack_from("<H", packet, 4)[0]

    if step_index > _MAX_STEP_INDEX:
        raise AmvAdpcmError("step index out of range: %d" % step_index)
    if coded_samples == 0:
        raise AmvAdpcmError("invalid coded sample count: 0")

    # FFmpeg-style in-packet sample cap truncation.
    if coded_samples > AMV_MAX_SAMPLES:
        coded_samples = AMV_MAX_SAMPLES

    payload = packet[_PACKET_HEADER_SIZE:]
    data_bytes_needed = (coded_samples + 1) // 2
    if len(payload) < data_bytes_needed:
        raise AmvAdpcmError(
            "short ADPCM packet: need %d data bytes for %d samples, got %d"
            % (data_bytes_needed, coded_samples, len(payload))
        )
    if len(payload) > data_bytes_needed:
        raise AmvAdpcmError(
            "trailing dirty bytes in packet: %d byte(s) after %d samples"
            % (len(payload) - data_bytes_needed, coded_samples)
        )

    samples = []
    step = IMA_STEP_TABLE[step_index]
    for i in range(coded_samples):
        # Low nibble first, then high nibble (FFmpeg ADPCM_IMA_AMV order).
        nibble = (payload[i >> 1] >> ((i & 1) * 4)) & 0x0F

        magnitude = nibble & 0x07
        diff = step >> 3
        if magnitude & 4:
            diff += step
        if magnitude & 2:
            diff += step >> 1
        if magnitude & 1:
            diff += step >> 2

        if nibble & 0x08:
            predictor -= diff
        else:
            predictor += diff
        predictor = _clip_int16(predictor)

        step_index += IMA_INDEX_TABLE[nibble]
        if step_index < 0:
            step_index = 0
        elif step_index > _MAX_STEP_INDEX:
            step_index = _MAX_STEP_INDEX
        step = IMA_STEP_TABLE[step_index]

        samples.append(predictor)

    return samples


def parse(data: bytes) -> dict:
    """Parse an ``.amva`` container and decode every packet to mono PCM."""
    if not isinstance(data, (bytes, bytearray)):
        raise AmvAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < _CONTAINER_HEADER_SIZE or buf[:4] != b"AMVA":
        raise AmvAdpcmError("invalid AMVA container header")

    sample_rate, num_packets = struct.unpack_from("<II", buf, 4)
    if sample_rate == 0:
        raise AmvAdpcmError("invalid sample rate")

    offset = _CONTAINER_HEADER_SIZE
    pcm = []
    packet_samples = []
    for packet_index in range(num_packets):
        if offset + 4 > len(buf):
            raise AmvAdpcmError(
                "truncated packet length prefix at packet %d" % packet_index
            )
        pkt_len = struct.unpack_from("<I", buf, offset)[0]
        offset += 4
        if pkt_len < _PACKET_HEADER_SIZE:
            raise AmvAdpcmError(
                "short packet %d: declared length %d below %d-byte header"
                % (packet_index, pkt_len, _PACKET_HEADER_SIZE)
            )
        if offset + pkt_len > len(buf):
            raise AmvAdpcmError(
                "truncated packet %d: need %d bytes, have %d"
                % (packet_index, pkt_len, len(buf) - offset)
            )
        packet = buf[offset:offset + pkt_len]
        offset += pkt_len

        samples = decode_packet(packet)
        packet_samples.append(len(samples))
        pcm.extend(samples)

    if offset != len(buf):
        raise AmvAdpcmError(
            "trailing dirty bytes after %d packet(s): %d byte(s)"
            % (num_packets, len(buf) - offset)
        )

    total_samples = len(pcm)
    pcm_le = struct.pack("<%dh" % total_samples, *pcm) if total_samples else b""
    return {
        "channels": 1,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": total_samples,
        "packet_samples": packet_samples,
        "duration": round(total_samples / sample_rate, 6),
        "peak": max((abs(sample) for sample in pcm), default=0),
        "first_samples": pcm[:8],
        "crc32": f"{zlib.crc32(pcm_le) & 0xFFFFFFFF:08x}",
    }
