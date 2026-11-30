"""Berkeley/IRCAM/CARL SoundFile (.sf) container demuxer and PCM/G.711 decoder."""
import struct
import zlib


class IrcamError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise IrcamError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 1024:
        raise IrcamError("IRCAM file shorter than 1024-byte header")
    magic = struct.unpack_from("<I", buf, 0)[0]
    if magic != 0x0001A364:
        raise IrcamError("only VAX little-endian magic 0x0001A364 is supported so far")
    sr_float, channels, fmt_tag = struct.unpack_from("<fII", buf, 4)
    if fmt_tag != 0x00002 or channels == 0:
        raise IrcamError("only pcm_s16le format is supported so far")
    sr = int(round(sr_float))
    raw = buf[1024:]
    ba = 2 * channels
    frames = len(raw) // ba
    samples = struct.unpack(f"<{frames * channels}h", raw[: frames * ba]) if frames else ()
    peak = max((abs(s) for s in samples), default=0)
    return {
        "endian": "le",
        "sample_rate": sr,
        "channels": channels,
        "codec": "pcm_s16le",
        "block_align": ba,
        "comment": "",
        "max_pos": [],
        "frames": frames,
        "duration": round(frames / sr, 6) if sr else 0.0,
        "peak": peak,
        "streams": [
            {
                "kind": "audio",
                "codec": "pcm_s16le",
                "sample_rate": sr,
                "channels": channels,
                "frames": frames,
                "bytes": len(raw),
                "raw_crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
                "pcm16_crc32": f"{zlib.crc32(raw[: frames * ba]) & 0xFFFFFFFF:08x}",
            }
        ],
    }
