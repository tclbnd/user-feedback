"""Escape / ARMovie RPL (.rpl) multimedia container demuxer."""
import re
import zlib


class RplError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"ARMovie"):
        raise RplError("bad RPL signature")
    text = data.decode("latin1")
    lines = text.splitlines()
    title = lines[1] if len(lines) > 1 else ""
    vfmt = int(lines[4].split()[0])
    w = int(lines[5].split()[0])
    h = int(lines[6].split()[0])
    bpp = int(lines[7].split()[0])
    fps = [int(float(lines[8].split()[0])), 1]
    afmt = int(lines[9].split()[0])
    if afmt != 0 or vfmt == 124:
        raise RplError("audio tracks and Escape 124 multi-frame splitting are not yet supported")
    fpc = int(lines[13].split()[0])
    nchunks = int(lines[14].split()[0])
    cat_off = int(lines[17].split()[0])
    cat_lines = data[cat_off:].decode("latin1").splitlines()
    packets = []
    vbytes = bytearray()
    for ci in range(nchunks):
        m = re.match(r"\s*(\d+)\s*,\s*(\d+)\s*;\s*(\d+)", cat_lines[ci])
        off, vs, asz = int(m.group(1)), int(m.group(2)), int(m.group(3))
        vp = data[off : off + vs]
        vbytes.extend(vp)
        packets.append({"stream": "video", "chunk": ci, "pts": ci * fpc, "size": vs, "crc32": f"{zlib.crc32(vp) & 0xFFFFFFFF:08x}"})
    return {
        "title": title,
        "chunks": nchunks,
        "frames_per_chunk": fpc,
        "frames": nchunks * fpc,
        "duration": round(nchunks * fpc / fps[0], 6),
        "streams": [{"kind": "video", "codec": f"video_{vfmt}", "width": w, "height": h, "bpp": bpp, "fps": fps, "bytes": len(vbytes), "crc32": f"{zlib.crc32(vbytes) & 0xFFFFFFFF:08x}"}],
        "packets": packets,
    }
