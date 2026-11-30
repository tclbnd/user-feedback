"""NTT TwinVQ (.vqf) bit-framed audio container demuxer.

A TwinVQ file starts with a 16 byte file header followed by a sequence of
tagged chunks (4 byte tag, big-endian 32 bit size, payload) and finally a
``DATA`` tag whose remaining bytes are a raw, non-byte-aligned bitstream of
fixed-length TwinVQ frames.  Frames are packed back-to-back at bit level, so
each demuxed packet carries a one byte leading-skip prefix telling the decoder
how many high bits of the first payload byte to discard.
"""
import struct
import zlib


class VqfError(ValueError):
    pass


_MAGICS = (b"TWIN97012000", b"TWIN00052200")

# COMM rate flag -> (sample rate in Hz, decoded PCM samples per frame)
_RATE_MODES = {
    8: (8000, 512),
    11: (11025, 512),
    16: (16000, 1024),
    22: (22050, 1024),
    24: (24000, 1024),
    32: (32000, 2048),
    44: (44100, 2048),
    48: (48000, 2048),
}

# Text metadata tags mapped to the normalized output key.
_META_TAGS = {
    b"NAME": "title",
    b"AUTH": "author",
    b"COMT": "comment",
    b"(c) ": "copyright",
    b"ALBM": "album",
    b"TRCK": "track",
}


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise VqfError("input must be bytes")
    buf = bytes(data)

    # ---- file header: "TWIN" + 8 char version + big-endian header size ----
    if len(buf) < 16 or buf[:12] not in _MAGICS:
        raise VqfError("invalid TwinVQ magic")
    version = buf[4:12].decode("ascii")
    (header_size,) = struct.unpack(">I", buf[12:16])
    header_end = 16 + header_size
    if header_end > len(buf):
        raise VqfError("header size exceeds file length")

    # ---- scan the chunk list up to the DATA tag ---------------------------
    comm = None
    dsiz = 0
    metadata = {}
    offset = 16
    while offset < header_end:
        if offset + 8 > header_end:
            raise VqfError("truncated chunk header")
        tag = buf[offset:offset + 4]
        (chunk_size,) = struct.unpack(">I", buf[offset + 4:offset + 8])
        payload_start = offset + 8
        payload_end = payload_start + chunk_size
        if payload_end > header_end:
            raise VqfError("chunk payload exceeds header bounds")
        payload = buf[payload_start:payload_end]

        if tag == b"COMM":
            if chunk_size != 12:
                raise VqfError("COMM chunk must be exactly 12 bytes")
            comm = payload
        elif tag == b"DSIZ":
            if chunk_size != 4:
                raise VqfError("DSIZ chunk must be exactly 4 bytes")
            (dsiz,) = struct.unpack(">I", payload)
        elif tag in _META_TAGS:
            key = _META_TAGS[tag]
            if key not in metadata:
                # latin-1 maps every byte 1:1 so tag text never fails.
                metadata[key] = payload.decode("latin-1").rstrip("\x00")
        # Unknown chunks (YEAR, _NTT, EDSC, MATT, ...) are tolerated.
        offset = payload_end

    if comm is None:
        raise VqfError("missing required COMM chunk")
    if buf[header_end:header_end + 4] != b"DATA":
        raise VqfError("missing required DATA chunk")
    bitstream = buf[header_end + 4:]

    # ---- parse the 12 byte COMM extradata ---------------------------------
    # Words: channel mode (0=mono, 1=stereo), bit rate in kbps, rate flag.
    # The rate flag also carries the packed frame bit length in this layout.
    channel_mode, bitrate_kbps, rate_flag = struct.unpack(">III", comm)
    if channel_mode not in (0, 1):
        raise VqfError("unsupported channel mode: %d" % channel_mode)
    channels = channel_mode + 1
    if rate_flag not in _RATE_MODES:
        raise VqfError("unsupported sample rate mode: %d" % rate_flag)
    sample_rate, samples_per_frame = _RATE_MODES[rate_flag]
    if bitrate_kbps <= 0:
        raise VqfError("unsupported bit rate mode: %d" % bitrate_kbps)
    bit_rate = bitrate_kbps * 1000
    frame_bit_len = rate_flag
    if frame_bit_len <= 0:
        raise VqfError("invalid frame bit length: %d" % frame_bit_len)

    # ---- demux the bit-packed frame stream --------------------------------
    total_bits = len(bitstream) * 8
    bit_pos = 0
    packet_skip_bits = []
    packet_sizes = []
    packets = []
    while total_bits - bit_pos >= frame_bit_len:
        skip = bit_pos & 7
        # Payload bytes needed to hold (frame_bit_len + leading skip) bits.
        payload_size = (frame_bit_len + skip + 7) // 8
        start_byte = bit_pos >> 3
        payload = bitstream[start_byte:start_byte + payload_size]
        packet = bytes((skip,)) + payload
        packet_skip_bits.append(skip)
        packet_sizes.append(len(packet))
        packets.append(packet)
        bit_pos += frame_bit_len

    frames = len(packets)
    return {
        "version": version,
        "channels": channels,
        "sample_rate": sample_rate,
        "bit_rate": bit_rate,
        "samples_per_frame": samples_per_frame,
        "frame_bit_len": frame_bit_len,
        "dsiz": dsiz,
        "metadata": metadata,
        "extradata_hex": comm.hex(),
        "frames": frames,
        "duration": frames * samples_per_frame,
        "packet_skip_bits": packet_skip_bits,
        "packet_sizes": packet_sizes,
        "packets_crc32": f"{zlib.crc32(b''.join(packets)) & 0xFFFFFFFF:08x}",
    }
