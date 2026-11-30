"""AmuseGraphics ADPCM_AGM audio stream container parser."""
import struct
import zlib


class AgmError(ValueError):
    pass


_MAGIC = b"AGMADPCM"
_HEADER_SIZE = 16

# Constants from FFmpeg's ADPCM_AGM decoder (libavcodec/adpcm.c).
_STEP_TABLE = (114, 114, 114, 114, 154, 204, 256, 306)
_MIN_STEP = 127
_MAX_STEP = 24576
_MAX_PRED = 32767


def _decode_packet(pkt: bytes, channels: int, out: list) -> None:
    """Decode one raw AV_CODEC_ID_ADPCM_AGM packet into interleaved samples."""
    # Per-channel headers: all predictors first, then all step sizes,
    # each stored as little-endian signed 16-bit values.
    preds = list(struct.unpack_from("<%dh" % channels, pkt, 0))
    steps = list(struct.unpack_from("<%dh" % channels, pkt, 2 * channels))

    k = 0
    for byte in pkt[4 * channels:]:
        for v in (byte & 0x0F, byte >> 4):
            n = k % channels
            k += 1
            mag = v & 0x07
            step = steps[n]
            # C-style integer division (truncation toward zero).
            delta = (2 * mag + 1) * step
            delta = delta // 8 if delta >= 0 else -((-delta) // 8)
            pred = preds[n] - delta if v & 0x08 else preds[n] + delta
            pred = min(max(pred, -_MAX_PRED), _MAX_PRED)
            step = (step * _STEP_TABLE[mag]) >> 7
            step = min(max(step, _MIN_STEP), _MAX_STEP)
            preds[n] = pred
            steps[n] = step
            out.append(pred)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AgmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < _HEADER_SIZE or buf[:8] != _MAGIC:
        raise AgmError("invalid AGMADPCM header")

    sample_rate, channels, reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise AgmError("invalid AGMADPCM sample rate")
    if channels not in (1, 2):
        raise AgmError("unsupported AGMADPCM channel count")
    if reserved != 0:
        raise AgmError("non-zero AGMADPCM reserved byte")

    hdr_bytes = 4 * channels
    samples = []
    pos = _HEADER_SIZE
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise AgmError("truncated packet")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len < hdr_bytes:
            raise AgmError("invalid packet payload")
        if pos + pkt_len > len(buf):
            raise AgmError("truncated packet")
        _decode_packet(buf[pos:pos + pkt_len], channels, samples)
        pos += pkt_len
    if pos != len(buf):
        raise AgmError("trailing bytes after final packet")

    per_ch = len(samples) // channels
    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    peak = max((abs(s) for s in samples), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
