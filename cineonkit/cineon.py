"""Kodak Cineon v4.5 (.cin) 10-bit film scan decoder."""
import struct
import zlib


class CineonError(ValueError):
    pass


CINEON_MAGIC_BE = 0x802A5FD7


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CineonError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 2048:
        raise CineonError("Cineon file shorter than 2048-byte header")

    magic = struct.unpack_from(">I", buf, 0)[0]
    if magic != CINEON_MAGIC_BE:
        raise CineonError(f"invalid Cineon magic: 0x{magic:08X}")

    channels = buf[193]
    if channels != 3:
        raise CineonError(f"unsupported channel count: {channels}")

    _d0, _d1, bpp, _pad, width, height = struct.unpack_from(">BBBBII", buf, 196)
    if bpp != 10 or width <= 0 or height <= 0:
        raise CineonError("invalid Cineon image parameters")

    image_offset = 2048
    need = image_offset + width * height * 4
    if need > len(buf):
        raise CineonError("truncated Cineon pixel payload")

    rgb = bytearray(width * height * 3)
    dst = 0
    for y in range(height):
        row_off = image_offset + y * width * 4
        words = struct.unpack_from(f">{width}I", buf, row_off)
        for w in words:
            rgb[dst] = int(round(((w >> 22) & 0x3FF) * 255 / 1023))
            rgb[dst + 1] = int(round(((w >> 12) & 0x3FF) * 255 / 1023))
            rgb[dst + 2] = int(round(((w >> 2) & 0x3FF) * 255 / 1023))
            dst += 3

    first_row = [list(rgb[i * 3 : i * 3 + 3]) for i in range(min(8, width))]
    return {
        "width": width,
        "height": height,
        "channels": channels,
        "bits_per_pixel": 10,
        "transfer": "linear",
        "image_offset": image_offset,
        "eol_padding": 0,
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}",
    }
