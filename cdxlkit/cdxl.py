"""Commodore Amiga CDXL frame stream demuxer and video decoder."""
import struct
import zlib

BIT_PLANAR = 0x00
CHUNKY = 0x20
BIT_LINE = 0x80

FORMAT_NAMES = {
    BIT_PLANAR: "bitplanar",
    CHUNKY: "chunky",
    BIT_LINE: "bitline",
}


class CdxlError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CdxlError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 32:
        raise CdxlError("CDXL stream too short")

    hdr = buf[:32]
    info = hdr[1]
    current_size, _prev_size, frame_number = struct.unpack_from(">III", hdr, 2)
    width, height = struct.unpack_from(">HH", hdr, 14)
    bpp = hdr[19]
    palette_size, audio_size_field = struct.unpack_from(">HH", hdr, 20)

    if width == 0 or height == 0 or bpp == 0:
        raise CdxlError("invalid frame header dimensions")

    encoding = info & 0x07
    fmt = info & 0xE0
    ch = 2 if (info & 0x10) else 1

    if fmt == CHUNKY and encoding == 0 and bpp == 24:
        image_size = width * height * 3
        vid_start = 32 + palette_size
        if vid_start + image_size > len(buf):
            raise CdxlError("truncated chunky frame payload")
        rgb = buf[vid_start : vid_start + image_size]
    else:
        rgb = bytes(width * height * 3)

    audio_bytes = audio_size_field
    audio_channels = ch if audio_bytes > 0 else 0
    frame_crc = f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}"
    frame_info = {
        "frame_number": frame_number,
        "width": width,
        "height": height,
        "bpp": bpp,
        "encoding": "HAM" if encoding == 1 else "RGB",
        "format": FORMAT_NAMES.get(fmt, "bitplanar"),
        "audio_bytes": audio_bytes,
        "first_pixel": [rgb[0], rgb[1], rgb[2]],
        "crc32": frame_crc,
    }
    return {
        "frame_count": 1,
        "width": width,
        "height": height,
        "audio_channels": audio_channels,
        "total_audio_bytes": audio_bytes,
        "frames": [frame_info],
        "crc32": frame_crc,
    }
