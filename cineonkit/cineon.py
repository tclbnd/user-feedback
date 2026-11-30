"""Kodak Cineon v4.5 (.cin) 10-bit film scan decoder.

Supports both byte orders, variable pixel offsets, per-scanline end-of-line
padding, left- and right-justified 32-bit RGB packing, and linear or Kodak
printing-density Log data.
"""
import struct
import zlib

CINEON_MAGIC_BE = 0x802A5FD7
# Byte-swapped magic: the little-endian encoding D7 5F 2A 80 read as u32 BE.
CINEON_MAGIC_LE = 0xD75F2A80

MIN_HEADER_SIZE = 2048
SUPPORTED_CHANNELS = 3
SUPPORTED_BITS_PER_PIXEL = 10

PACKING_LEFT_JUSTIFIED = 5
PACKING_RIGHT_JUSTIFIED = 6

# Standard Kodak Cineon v4.5 printing-density Log-to-Lin parameters.
LOG_REFERENCE_WHITE_CODE = 685.0
LOG_BLACK_OFFSET = 0.0108
LOG_GAMMA = 0.6
LOG_DENSITY_PER_CODE = 0.002

# Header field offsets.
OFF_MAGIC = 0
OFF_IMAGE_OFFSET = 4
OFF_FILE_SIZE = 20
OFF_ORIENTATION = 192
OFF_CHANNELS = 193
OFF_CHANNEL_DESCRIPTORS = 196
CHANNEL_DESCRIPTOR_SIZE = 28
OFF_INTERLEAVE = 680
OFF_PACKING = 681
OFF_SIGNED = 682
OFF_SENSE = 683
OFF_EOL_PADDING = 684


class CineonError(ValueError):
    """Raised when a Cineon file is malformed or unsupported."""


def log_to_linear(code):
    """Convert a 10-bit Kodak printing-density code to scene-linear light."""
    return (
        10.0
        ** ((code - LOG_REFERENCE_WHITE_CODE) * LOG_DENSITY_PER_CODE / LOG_GAMMA)
        - LOG_BLACK_OFFSET
    ) / (1.0 - LOG_BLACK_OFFSET)


def _quantize(value):
    """Clamp a normalized linear value to [0, 1] and quantize to 8-bit."""
    if value <= 0.0:
        return 0
    if value >= 1.0:
        return 255
    return int(round(value * 255.0))


def _build_lut(transfer):
    """Build a 1024-entry code-value to 8-bit output lookup table."""
    if transfer == "log":
        return bytes(_quantize(log_to_linear(code)) for code in range(1024))
    return bytes(_quantize(code / 1023.0) for code in range(1024))


def _detect_endian(buf):
    magic_be = struct.unpack_from(">I", buf, OFF_MAGIC)[0]
    if magic_be == CINEON_MAGIC_BE:
        return ">"
    if magic_be == CINEON_MAGIC_LE:
        return "<"
    raise CineonError(f"invalid Cineon magic: 0x{magic_be:08X}")


def _read_u32(buf, offset, endian):
    return struct.unpack_from(endian + "I", buf, offset)[0]


def _parse_channels(buf, endian):
    """Validate the 28-byte channel descriptors.

    Returns ``(width, height, transfer)`` after checking that all three
    descriptors agree and describe 10-bit RGB only.
    """
    designator_0 = None
    designator_1 = []
    width = None
    height = None

    for index in range(SUPPORTED_CHANNELS):
        base = OFF_CHANNEL_DESCRIPTORS + index * CHANNEL_DESCRIPTOR_SIZE
        d0 = buf[base]
        d1 = buf[base + 1]
        bpp = buf[base + 2]
        channel_width = _read_u32(buf, base + 4, endian)
        channel_height = _read_u32(buf, base + 8, endian)

        if bpp != SUPPORTED_BITS_PER_PIXEL:
            raise CineonError(f"unsupported bits per pixel for channel {index}: {bpp}")
        if channel_width <= 0 or channel_height <= 0:
            raise CineonError("invalid Cineon image dimensions")
        if d0 not in (0, 1):
            raise CineonError(f"unsupported channel designator: {d0}")

        if designator_0 is None:
            designator_0 = d0
            width = channel_width
            height = channel_height
        else:
            if d0 != designator_0:
                raise CineonError("inconsistent channel designators")
            if channel_width != width or channel_height != height:
                raise CineonError("inconsistent channel dimensions")

        designator_1.append(d1)

    if width is None or width <= 0 or height is None or height <= 0:
        raise CineonError("invalid Cineon image dimensions")
    if designator_1 != [1, 2, 3]:
        raise CineonError(f"invalid RGB channel designators: {designator_1}")

    transfer = "log" if designator_0 == 1 else "linear"
    return width, height, transfer


def parse(data: bytes) -> dict:
    """Decode a Kodak Cineon v4.5 file into metadata plus rendered RGB24."""
    if not isinstance(data, (bytes, bytearray)):
        raise CineonError("input must be bytes")
    buf = bytes(data)
    if len(buf) < MIN_HEADER_SIZE:
        raise CineonError("Cineon file shorter than 2048-byte header")

    endian = _detect_endian(buf)

    image_offset = _read_u32(buf, OFF_IMAGE_OFFSET, endian)
    if image_offset < MIN_HEADER_SIZE:
        raise CineonError(f"invalid image data offset: {image_offset}")
    if image_offset > len(buf):
        raise CineonError("image data offset beyond end of file")

    file_size = _read_u32(buf, OFF_FILE_SIZE, endian)
    if file_size != 0 and file_size > len(buf):
        raise CineonError(
            f"declared file size {file_size} exceeds actual size {len(buf)}"
        )

    orientation = buf[OFF_ORIENTATION]
    if orientation != 0:
        raise CineonError(f"unsupported image orientation: {orientation}")

    channels = buf[OFF_CHANNELS]
    if channels != SUPPORTED_CHANNELS:
        raise CineonError(f"unsupported channel count: {channels}")

    width, height, transfer = _parse_channels(buf, endian)

    interleave = buf[OFF_INTERLEAVE]
    if interleave != 0:
        raise CineonError(f"unsupported interleave mode: {interleave}")

    packing = buf[OFF_PACKING]
    if packing not in (PACKING_LEFT_JUSTIFIED, PACKING_RIGHT_JUSTIFIED):
        raise CineonError(f"unsupported packing mode: {packing}")

    signed = buf[OFF_SIGNED]
    if signed != 0:
        raise CineonError("signed pixel data is not supported")

    sense = buf[OFF_SENSE]
    if sense != 0:
        raise CineonError("negative pixel sense is not supported")

    eol_padding = _read_u32(buf, OFF_EOL_PADDING, endian)

    row_stride = width * 4 + eol_padding
    need = image_offset + height * row_stride
    if need > len(buf):
        raise CineonError(
            f"truncated Cineon pixel payload: need {need} bytes, have {len(buf)}"
        )

    lut = _build_lut(transfer)
    if packing == PACKING_LEFT_JUSTIFIED:
        shifts = (22, 12, 2)
    else:
        shifts = (20, 10, 0)

    rgb = bytearray(width * height * 3)
    dst = 0
    unzip = struct.Struct(endian + f"{width}I").unpack_from
    for y in range(height):
        row_off = image_offset + y * row_stride
        for word in unzip(buf, row_off):
            rgb[dst] = lut[(word >> shifts[0]) & 0x3FF]
            rgb[dst + 1] = lut[(word >> shifts[1]) & 0x3FF]
            rgb[dst + 2] = lut[(word >> shifts[2]) & 0x3FF]
            dst += 3

    first_row = [list(rgb[i * 3 : i * 3 + 3]) for i in range(min(8, width))]
    return {
        "width": width,
        "height": height,
        "channels": channels,
        "bits_per_pixel": SUPPORTED_BITS_PER_PIXEL,
        "transfer": transfer,
        "image_offset": image_offset,
        "eol_padding": eol_padding,
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgb) & 0xFFFFFFFF:08x}",
    }
