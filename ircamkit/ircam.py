"""Berkeley/IRCAM/CARL SoundFile (.sf) container demuxer and PCM/G.711 decoder.

File layout (all multi-byte fields after the magic use the byte order
selected by the magic number):

    offset  size  field
    0       4     magic: little-endian uint32, one of 0x0001A364..0x0007A364
    4       4     sample rate (IEEE-754 float32)
    8       4     channel count (uint32)
    12      4     packing mode / encoding tag (uint32)
    16      1008  info region: chain of tagged blocks
    1024    ..    audio payload

Each info block is a uint16 total block size (including the 4 bytes of
size+code), a uint16 code, then size-4 bytes of payload, padded to a
4-byte boundary.  Codes: 0 = SF_END, 1 = SF_MAXAMP, 2 = SF_COMMENT.
SF_MAXAMP carries one float32 peak amplitude per channel followed by one
int32 peak sample position per channel.
"""
import math
import struct
import zlib


class IrcamError(ValueError):
    pass


HEADER_SIZE = 1024

# Magic numbers (always stored little-endian on disk).  The variant byte
# selects the byte order of everything after the magic: 0x02 is the
# big-endian (Sun) variant, all others are little-endian.
_MAGICS = {
    0x0001A364: "le",  # VAX / Intel
    0x0002A364: "be",  # Sun / big-endian
    0x0003A364: "le",
    0x0004A364: "le",
    0x0005A364: "le",
    0x0006A364: "le",
    0x0007A364: "le",
}

# Packing modes -> (codec base name, bytes per sample, decoder kind).
_FORMATS = {
    0x00000001: ("pcm_s8", 1, "s8"),
    0x00000002: ("pcm_s16", 2, "s16"),
    0x00000003: ("pcm_f32", 4, "f32"),
    0x00000004: ("pcm_s32", 4, "s32"),
    0x00000005: ("pcm_f64", 8, "f64"),
    0x00000006: ("pcm_s24", 3, "s24"),
    0x00010001: ("pcm_alaw", 1, "alaw"),
    0x00010002: ("pcm_mulaw", 1, "mulaw"),
}

# Info block codes.
_SF_END = 0
_SF_MAXAMP = 1
_SF_COMMENT = 2


def _build_alaw_table():
    """ITU-T G.711 A-law companding byte -> signed 16-bit linear PCM."""
    table = []
    for byte in range(256):
        a = byte ^ 0x55
        t = (a & 0x0F) << 4
        seg = (a & 0x70) >> 4
        if seg == 0:
            t += 8
        elif seg == 1:
            t += 0x108
        else:
            t += 0x108
            t <<= seg - 1
        table.append(t if a & 0x80 else -t)
    return table


def _build_mulaw_table():
    """ITU-T G.711 u-law companding byte -> signed 16-bit linear PCM."""
    table = []
    for byte in range(256):
        u = ~byte & 0xFF
        t = ((u & 0x0F) << 3) + 0x84
        t <<= (u & 0x70) >> 4
        table.append(0x84 - t if u & 0x80 else t - 0x84)
    return table


_ALAW_TABLE = _build_alaw_table()
_MULAW_TABLE = _build_mulaw_table()


def _float_to_s16(x):
    if not math.isfinite(x):
        raise IrcamError("non-finite sample in floating-point audio data")
    v = int(round(x * 32767.0))
    if v < -32768:
        return -32768
    if v > 32767:
        return 32767
    return v


def _decode_samples(raw, kind, bo, count):
    """Decode *count* raw samples of *kind* to signed 16-bit PCM values."""
    if count == 0:
        return []
    if kind == "s8":
        return [v << 8 for v in struct.unpack(f"{count}b", raw)]
    if kind == "s16":
        return list(struct.unpack(bo + f"{count}h", raw))
    if kind == "s24":
        byteorder = "little" if bo == "<" else "big"
        return [
            int.from_bytes(raw[i * 3 : i * 3 + 3], byteorder, signed=True) >> 8
            for i in range(count)
        ]
    if kind == "s32":
        return [v >> 16 for v in struct.unpack(bo + f"{count}i", raw)]
    if kind == "f32":
        return [_float_to_s16(v) for v in struct.unpack(bo + f"{count}f", raw)]
    if kind == "f64":
        return [_float_to_s16(v) for v in struct.unpack(bo + f"{count}d", raw)]
    if kind == "alaw":
        return [_ALAW_TABLE[b] for b in raw]
    if kind == "mulaw":
        return [_MULAW_TABLE[b] for b in raw]
    raise IrcamError(f"unknown decoder kind {kind!r}")


def _parse_tags(buf, bo, channels):
    """Walk the tagged info-block chain inside the 1024-byte header."""
    comment = ""
    max_pos = []
    offset = 16
    while offset < HEADER_SIZE:
        size, code = struct.unpack_from(bo + "HH", buf, offset)
        if code == _SF_END:
            break
        if size < 4 or size % 4:
            raise IrcamError(
                f"malformed info block at offset {offset}: bad size {size}"
            )
        if offset + size > HEADER_SIZE:
            raise IrcamError(
                f"info block at offset {offset} overruns 1024-byte header"
            )
        data = buf[offset + 4 : offset + size]
        if code == _SF_COMMENT:
            try:
                comment = data.split(b"\x00", 1)[0].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise IrcamError(f"SF_COMMENT is not valid UTF-8: {exc}") from exc
        elif code == _SF_MAXAMP:
            need = 8 * channels
            if len(data) < need:
                raise IrcamError(
                    f"SF_MAXAMP block holds {len(data)} bytes, "
                    f"need {need} for {channels} channel(s)"
                )
            max_pos = list(
                struct.unpack_from(bo + f"{channels}i", data, 4 * channels)
            )
        # Unknown block codes are skipped for forward compatibility.
        offset += size
    return comment, max_pos


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise IrcamError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE:
        raise IrcamError("IRCAM file shorter than 1024-byte header")

    magic = struct.unpack_from("<I", buf, 0)[0]
    endian = _MAGICS.get(magic)
    if endian is None:
        raise IrcamError(f"unrecognised IRCAM magic 0x{magic:08x}")
    bo = "<" if endian == "le" else ">"

    sr_float, channels, fmt_tag = struct.unpack_from(bo + "fII", buf, 4)
    if not math.isfinite(sr_float) or sr_float <= 0:
        raise IrcamError(f"invalid sample rate {sr_float!r}")
    if channels == 0:
        raise IrcamError("invalid channel count 0")
    fmt = _FORMATS.get(fmt_tag)
    if fmt is None:
        raise IrcamError(f"unsupported packing mode 0x{fmt_tag:08x}")
    base_codec, width, kind = fmt
    codec = base_codec if width == 1 else base_codec + endian

    comment, max_pos = _parse_tags(buf, bo, channels)

    sr = int(round(sr_float))
    raw = buf[HEADER_SIZE:]
    ba = width * channels
    if len(raw) % ba:
        raise IrcamError(
            f"payload of {len(raw)} bytes is not a multiple of block align {ba}"
        )
    frames = len(raw) // ba
    count = frames * channels
    samples = _decode_samples(raw, kind, bo, count)
    pcm16 = struct.pack(f"<{count}h", *samples)
    peak = max((abs(s) for s in samples), default=0)
    return {
        "endian": endian,
        "sample_rate": sr,
        "channels": channels,
        "codec": codec,
        "block_align": ba,
        "comment": comment,
        "max_pos": max_pos,
        "frames": frames,
        "duration": round(frames / sr_float, 6),
        "peak": peak,
        "streams": [
            {
                "kind": "audio",
                "codec": codec,
                "sample_rate": sr,
                "channels": channels,
                "frames": frames,
                "bytes": len(raw),
                "raw_crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
                "pcm16_crc32": f"{zlib.crc32(pcm16) & 0xFFFFFFFF:08x}",
            }
        ],
    }
