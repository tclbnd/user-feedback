"""Microsoft XAudio 2 xWMA (.xwm) RIFF audio container demuxer.

An xWMA file is a RIFF container whose form type is ``XWMA`` and which holds
a mandatory ``fmt `` chunk (a ``WAVEFORMATEX`` header describing WMAv2 or
WMA Pro), an optional ``dpds`` chunk with one cumulative sample timestamp per
audio packet and a mandatory ``data`` chunk carrying the encoded packets.
Packets are ``block_align`` bytes apart, except for the final truncated one.
"""
import struct
import zlib


class XwmaError(ValueError):
    pass


_RIFF_TAG = b"RIFF"
_XWMA_FORM = b"XWMA"
_FMT_TAG = b"fmt "
_DPDS_TAG = b"dpds"
_DATA_TAG = b"data"

_CODEC_TAGS = {
    0x0161: "wmav2",
    0x0162: "wmapro",
}

# A plain WAVEFORMATEX header is 16 bytes; with cbSize it grows to 18+.
_FMT_BASE_SIZE = 16
_FMT_CBSIZE_SIZE = 18


def _u32(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<I", buf, offset)[0]


def parse(data: bytes) -> dict:
    """Demux an xWMA container and return the stream description dict."""
    if not isinstance(data, (bytes, bytearray)):
        raise XwmaError("input must be bytes")
    buf = bytes(data)

    # --- RIFF/XWMA container header, immediately followed by the fmt chunk ---
    # 12-byte RIFF header + 8-byte chunk header + 16-byte WAVEFORMATEX base.
    if (
        len(buf) < 36
        or buf[0:4] != _RIFF_TAG
        or buf[8:12] != _XWMA_FORM
        or buf[12:16] != _FMT_TAG
    ):
        raise XwmaError("invalid RIFF/XWMA header")

    riff_size = _u32(buf, 4)
    riff_end = 8 + riff_size
    if riff_end > len(buf):
        raise XwmaError("truncated RIFF payload")

    # --- fmt chunk (mandatory first chunk) ---
    fmt_size = _u32(buf, 16)
    fmt_body = 20
    fmt_end = fmt_body + fmt_size
    if fmt_size < _FMT_BASE_SIZE or fmt_end > riff_end:
        raise XwmaError("invalid fmt chunk")

    (
        fmt_tag,
        channels,
        sample_rate,
        avg_bytes_per_sec,
        block_align,
        bits_per_sample,
    ) = struct.unpack_from("<HHIIHH", buf, fmt_body)

    codec = _CODEC_TAGS.get(fmt_tag)
    if codec is None:
        raise XwmaError("unsupported codec tag: 0x%04x" % fmt_tag)
    if channels == 0 or sample_rate == 0 or block_align == 0:
        raise XwmaError("invalid fmt chunk parameters")

    # Codec extradata: keep an explicit WAVEFORMATEX extension verbatim,
    # otherwise synthesize an 18-byte WAVEFORMATEX with cbSize == 0 so that
    # downstream WMA decoders always have a well-formed extension header.
    if fmt_size == _FMT_BASE_SIZE:
        extradata = struct.pack(
            "<HHIIHHH",
            fmt_tag,
            channels,
            sample_rate,
            avg_bytes_per_sec,
            block_align,
            bits_per_sample,
            0,  # cbSize
        )
    else:
        if fmt_size < _FMT_CBSIZE_SIZE:
            raise XwmaError("invalid fmt chunk")
        extradata = buf[fmt_body:fmt_end]

    # --- Traverse every remaining RIFF chunk ---
    seen_chunks = {_FMT_TAG}
    dpds_entries = []
    data_payload = None

    offset = fmt_end + (fmt_size & 1)  # RIFF pads odd-sized chunks to words
    while offset < riff_end:
        if offset + 8 > riff_end:
            raise XwmaError("truncated chunk header")
        tag = bytes(buf[offset:offset + 4])
        chunk_size = _u32(buf, offset + 4)
        body_start = offset + 8
        body_end = body_start + chunk_size
        if body_end > riff_end:
            raise XwmaError("truncated chunk payload: %r" % tag)

        if tag in (_FMT_TAG, _DPDS_TAG, _DATA_TAG):
            if tag in seen_chunks:
                raise XwmaError("duplicate %r chunk" % tag.decode("ascii"))
            seen_chunks.add(tag)

        if tag == _DPDS_TAG:
            if chunk_size == 0:
                raise XwmaError("empty dpds chunk")
            if chunk_size % 4 != 0:
                raise XwmaError("malformed dpds chunk")
            dpds_entries = list(
                struct.unpack_from("<%dI" % (chunk_size // 4), buf, body_start)
            )
            previous = 0
            for timestamp in dpds_entries:
                # Entries are strictly increasing cumulative sample positions.
                if timestamp <= previous:
                    raise XwmaError("malformed dpds chunk")
                previous = timestamp
        elif tag == _DATA_TAG:
            if chunk_size == 0:
                raise XwmaError("empty data chunk")
            data_payload = buf[body_start:body_end]
        # Unknown chunks (e.g. LIST) are tolerated and skipped per RIFF rules.

        offset = body_end + (chunk_size & 1)

    if data_payload is None:
        raise XwmaError("missing data chunk")

    # --- Split the data payload into block-aligned audio packets ---
    packet_sizes = []
    remaining = len(data_payload)
    while remaining > 0:
        packet_size = min(block_align, remaining)
        packet_sizes.append(packet_size)
        remaining -= packet_size
    frames = len(packet_sizes)

    # --- Seek index and duration from dpds ---
    if dpds_entries:
        if len(dpds_entries) != frames:
            raise XwmaError("dpds entry count does not match packet count")
        seek_index = []
        byte_offset = 0
        for packet_size, timestamp in zip(packet_sizes, dpds_entries):
            seek_index.append([byte_offset, timestamp])
            byte_offset += packet_size
        duration = dpds_entries[-1]
    else:
        seek_index = []
        duration = 0

    # --- Bitrate normalization ---
    if avg_bytes_per_sec:
        bit_rate = avg_bytes_per_sec * 8
    elif duration:
        # Fallback used by xWMA muxers that leave nAvgBytesPerSec at zero:
        # derive the effective bitrate from payload size and total duration.
        bit_rate = (
            len(data_payload) * 8 * sample_rate + duration // 2
        ) // duration
    else:
        raise XwmaError("cannot determine stream bit rate")

    return {
        "codec": codec,
        "channels": channels,
        "sample_rate": sample_rate,
        "bits_per_sample": bits_per_sample,
        "bit_rate": bit_rate,
        "block_align": block_align,
        "extradata_hex": extradata.hex(),
        "duration": duration,
        "frames": frames,
        "packet_sizes": packet_sizes,
        "seek_index": seek_index,
        "data_crc32": "%08x" % (zlib.crc32(data_payload) & 0xFFFFFFFF),
    }
