"""TechnoTrend MPEG-2 PVA (.pva) broadcast demuxer."""
import struct
import zlib

PVA_MAGIC = b"AV"


class PvaError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        raise PvaError("truncated PVA stream")
    data = bytes(data)
    if data[:2] != PVA_MAGIC:
        raise PvaError("missing PVA syncword")
    pos = 0
    packets = []
    video_bytes = bytearray()
    while pos + 8 <= len(data):
        if data[pos : pos + 2] != PVA_MAGIC:
            raise PvaError("lost PVA sync")
        sid = data[pos + 2]
        counter = data[pos + 3]
        flags = data[pos + 5]
        length = struct.unpack_from(">H", data, pos + 6)[0]
        pos += 8
        if sid != 1:
            raise PvaError("audio PES streams not yet supported")
        payload = data[pos : pos + length]
        pos += length
        video_bytes.extend(payload)
        packets.append({
            "stream": "video",
            "counter": counter,
            "pts": None,
            "pre_bytes": 0,
            "post_bytes": 0,
            "size": len(payload),
            "crc32": f"{zlib.crc32(payload) & 0xFFFFFFFF:08x}",
        })
    return {
        "streams": [{"kind": "video", "bytes": len(video_bytes), "crc32": f"{zlib.crc32(video_bytes) & 0xFFFFFFFF:08x}"}],
        "frames": len(packets),
        "resync_bytes": 0,
        "duration": 0.0,
        "packets": packets,
    }
