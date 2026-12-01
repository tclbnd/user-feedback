"""Commodore Amiga CDXL frame-stream demuxer and video decoder.

The chunk layout and the pixel reassembly follow the Commodore CDXL
specification as implemented by FFmpeg's ``libavformat/cdxl.c``
(back-to-back chunk demuxing) and ``libavcodec/cdxl.c`` (video
decoding):

* header is 32 bytes, big-endian;
* ``info`` bits ``0xE0`` select the layout (bitplanar / chunky /
  bitline), bit ``0x10`` flags stereo audio and bits ``0x07`` select
  the colour encoding (``0`` = palette/RGB, ``1`` = HAM);
* planar rows are packed MSB-first into big-endian 16-bit words and
  padded to a 16-bit boundary;
* palettes are 12-bit Amiga ``0x0RGB`` words (plus packed 24-bit RGB
  triplets for the extended palette variant);
* HAM6/HAM8 keep a per-row R/G/B hold state with the standard
  ``00`` palette / ``01`` red / ``10`` green / ``11`` blue control
  codes.

Every decoded frame is returned as row-major packed 24-bit RGB
(``[R, G, B]`` per pixel); the reported CRC-32 is computed over those
packed bytes.
"""

import struct
import zlib

# Header ``info`` layout selectors (``info & 0xE0``).
BIT_PLANAR = 0x00  # plane-major bitplanes (Amiga standard)
CHUNKY = 0x20      # chunky pixels (byte indices or 24-bit triplets)
BIT_LINE = 0x80    # per-scanline interleaved bitplanes ("bitline")

FORMAT_NAMES = {
    BIT_PLANAR: "bitplanar",
    CHUNKY: "chunky",
    BIT_LINE: "bitline",
}

ENCODING_RGB = 0
ENCODING_HAM = 1

HEADER_SIZE = 32
TYPE_CDXL = 0x01

# The real bounds are enforced by the chunk size; this only keeps a
# malformed header from triggering a gigantic allocation.
MAX_DIMENSION = 65535


class CdxlError(ValueError):
    """Raised when a CDXL stream is malformed, truncated or unsupported."""


# ---------------------------------------------------------------------------
# Colour / palette helpers
# ---------------------------------------------------------------------------

def _nibble_to_byte(value):
    """Expand a 4-bit Amiga colour component to 8 bits (``n * 0x11``)."""
    value &= 0x0F
    return (value << 4) | value


def _component_to_byte(value, bits):
    """Expand a ``bits``-wide HAM modifier value to an 8-bit channel."""
    if bits == 4:  # HAM6: replicate the nibble
        return _nibble_to_byte(value)
    if bits == 6:  # HAM8: replicate the six bits
        value &= 0x3F
        return (value << 2) | (value >> 4)
    raise CdxlError("unsupported HAM modifier width: %d bits" % bits)


def parse_palette(palette_data, palette_size):
    """Parse palette bytes into a list of ``(r, g, b)`` 8-bit tuples.

    Recognised encodings:

    * **12-bit Amiga palette** -- big-endian 16-bit words of the form
      ``0x0RGB`` (four bits per channel), expanded with
      ``n * 0x11``.  This is the encoding used by FFmpeg's CDXL
      decoder and by every planar/HAM stream shipped as an example.
    * **24-bit palette** -- packed ``R, G, B`` triplets, three bytes
      per entry.

    ``palette_size == 0`` yields an empty palette (uncompressed 24-bit
    chunky frames carry raw RGB triplets and no palette).
    """
    if palette_size < 0:
        raise CdxlError("invalid palette size: %d" % palette_size)
    if palette_size == 0:
        return []
    if palette_size > len(palette_data):
        raise CdxlError("palette data truncated")

    raw = bytes(palette_data[:palette_size])
    u16_fit = (palette_size % 2 == 0)
    rgb24_fit = (palette_size % 3 == 0)

    if u16_fit and not rgb24_fit:
        words = struct.unpack(">%dH" % (palette_size // 2), raw)
        return _palette_from_12bit_words(words)

    if rgb24_fit and not u16_fit:
        return [(raw[i], raw[i + 1], raw[i + 2])
                for i in range(0, palette_size, 3)]

    if u16_fit and rgb24_fit:
        # Both interpretations fit the byte count.  Genuine 12-bit Amiga
        # words always have the top nibble clear (word == 0x0RGB); use
        # that signature to disambiguate.
        words = struct.unpack(">%dH" % (palette_size // 2), raw)
        if all((word & 0xF000) == 0 for word in words):
            return _palette_from_12bit_words(words)
        return [(raw[i], raw[i + 1], raw[i + 2])
                for i in range(0, palette_size, 3)]

    raise CdxlError("invalid palette size: %d bytes" % palette_size)


def _palette_from_12bit_words(words):
    palette = []
    for word in words:
        palette.append((
            _nibble_to_byte(word >> 8),
            _nibble_to_byte(word >> 4),
            _nibble_to_byte(word),
        ))
    return palette


def _palette_colour(palette, index):
    if index < 0 or index >= len(palette):
        raise CdxlError(
            "palette index %d out of range (palette holds %d entries)"
            % (index, len(palette))
        )
    return palette[index]


# ---------------------------------------------------------------------------
# Video reassembly
# ---------------------------------------------------------------------------

def _row_byte_width(width):
    """Bytes occupied by one 16-bit-aligned plane row."""
    return ((width + 15) // 16) * 2


def _fill_plane_bits(values, width, y, plane, row):
    """OR one bitplane row into the assembled per-pixel values."""
    for x in range(width):
        word_index = x >> 4
        bit_shift = 15 - (x & 15)  # first pixel lives in the MSB
        byte_pos = word_index * 2
        if byte_pos + 1 >= len(row):
            raise CdxlError("truncated 16-bit plane row")
        word = (row[byte_pos] << 8) | row[byte_pos + 1]
        if (word >> bit_shift) & 1:
            values[y * width + x] |= 1 << plane


def _assemble_planar_values(video, width, height, bpp, fmt):
    """Reassemble ``bpp``-bit pixel values from planar/bitline payload.

    Bit plane ``p`` supplies bit ``p`` of the pixel value (plane 0 is
    the least significant bit, as on Amiga hardware).  Each plane row
    is padded to a whole number of big-endian 16-bit words with the
    first pixel in the most significant bit.
    """
    row_bytes = _row_byte_width(width)
    needed = height * bpp * row_bytes
    if len(video) < needed:
        raise CdxlError(
            "truncated %s video payload: need %d bytes, have %d"
            % (FORMAT_NAMES.get(fmt, "planar"), needed, len(video))
        )

    values = [0] * (width * height)

    if fmt == BIT_PLANAR:
        # Plane-major ordering: all rows of plane 0, then plane 1, ...
        for plane in range(bpp):
            plane_base = plane * height * row_bytes
            for y in range(height):
                start = plane_base + y * row_bytes
                row = video[start:start + row_bytes]
                _fill_plane_bits(values, width, y, plane, row)
    else:  # BIT_LINE
        # Line-interleaved ordering: for each scanline, all planes.
        for y in range(height):
            line_base = y * bpp * row_bytes
            for plane in range(bpp):
                start = line_base + plane * row_bytes
                row = video[start:start + row_bytes]
                _fill_plane_bits(values, width, y, plane, row)

    return values


def _decode_indexed_rgb(values, width, height, palette):
    """Map assembled palette indices to packed RGB24 bytes."""
    rgb = bytearray(width * height * 3)
    for i, index in enumerate(values):
        r, g, b = _palette_colour(palette, index)
        pos = i * 3
        rgb[pos] = r
        rgb[pos + 1] = g
        rgb[pos + 2] = b
    return bytes(rgb)


def _decode_ham(values, width, height, palette, bpp):
    """Decode HAM6 (6 planes) / HAM8 (8 planes) to packed RGB24.

    The top two bits of each assembled value are the control code and
    the remaining ``bpp - 2`` bits are the palette index (control
    ``00``) or the replacement component value (controls ``01/10/11``
    for red/green/blue).  The hold registers reset to black at the
    start of every scanline.
    """
    index_bits = bpp - 2
    if index_bits not in (4, 6):
        raise CdxlError("unsupported HAM bit depth: %d bitplanes" % bpp)
    index_mask = (1 << index_bits) - 1

    rgb = bytearray(width * height * 3)
    for y in range(height):
        hold_r = hold_g = hold_b = 0
        row_start = y * width
        for x in range(width):
            value = values[row_start + x]
            control = value >> index_bits
            modifier = value & index_mask

            if control == 0:
                hold_r, hold_g, hold_b = _palette_colour(palette, modifier)
            elif control == 1:  # modify red
                hold_r = _component_to_byte(modifier, index_bits)
            elif control == 2:  # modify green
                hold_g = _component_to_byte(modifier, index_bits)
            else:  # control == 3: modify blue
                hold_b = _component_to_byte(modifier, index_bits)

            pos = (row_start + x) * 3
            rgb[pos] = hold_r
            rgb[pos + 1] = hold_g
            rgb[pos + 2] = hold_b

    return bytes(rgb)


def _decode_chunky(video, width, height, bpp, palette):
    """Decode a chunky payload: raw 24-bit triplets or byte indices."""
    pixel_count = width * height
    if bpp == 24:
        image_bytes = pixel_count * 3
        if len(video) < image_bytes:
            raise CdxlError("truncated 24-bit chunky frame payload")
        return bytes(video[:image_bytes])

    if not 1 <= bpp <= 8:
        raise CdxlError("unsupported chunky bits-per-pixel: %d" % bpp)
    if len(video) < pixel_count:
        raise CdxlError("truncated indexed chunky frame payload")
    if not palette:
        raise CdxlError("indexed chunky frame has no palette")
    return _decode_indexed_rgb(list(video[:pixel_count]), width, height, palette)


# ---------------------------------------------------------------------------
# Stream demuxing
# ---------------------------------------------------------------------------

def parse(data):
    """Parse a complete CDXL byte stream and decode every frame.

    See ``README.md`` for the returned dictionary schema.  Raises
    :class:`CdxlError` for any malformed header, unsupported variant or
    truncated chunk/payload.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise CdxlError("input must be bytes")
    buf = bytes(data)

    if len(buf) < HEADER_SIZE:
        raise CdxlError(
            "CDXL stream too short: need %d-byte header but got %d bytes"
            % (HEADER_SIZE, len(buf))
        )

    frames = []
    stream_rgb = bytearray()
    total_audio_bytes = 0
    any_stereo_audio = False
    first_width = None
    first_height = None

    offset = 0
    while offset < len(buf):
        if len(buf) - offset < HEADER_SIZE:
            raise CdxlError("truncated CDXL header at offset %d" % offset)

        hdr = buf[offset:offset + HEADER_SIZE]
        type_byte = hdr[0]
        info = hdr[1]
        current_size, _previous_size, frame_number = struct.unpack_from(
            ">III", hdr, 2
        )
        width, height = struct.unpack_from(">HH", hdr, 14)
        bpp = hdr[19]
        palette_size, audio_size = struct.unpack_from(">HH", hdr, 20)

        if type_byte != TYPE_CDXL:
            raise CdxlError(
                "unsupported CDXL type byte 0x%02x at offset %d"
                % (type_byte, offset)
            )

        fmt = info & 0xE0
        encoding = info & 0x07
        stereo = bool(info & 0x10)

        if fmt not in FORMAT_NAMES:
            raise CdxlError(
                "unsupported pixel format selector 0x%02x (info=0x%02x) "
                "at offset %d" % (fmt, info, offset)
            )
        if encoding not in (ENCODING_RGB, ENCODING_HAM):
            raise CdxlError(
                "unsupported colour encoding %d (info=0x%02x) at offset %d"
                % (encoding, info, offset)
            )
        if width == 0 or height == 0:
            raise CdxlError(
                "invalid frame dimensions %dx%d at offset %d"
                % (width, height, offset)
            )
        if width > MAX_DIMENSION or height > MAX_DIMENSION:
            raise CdxlError(
                "frame dimensions %dx%d exceed supported maximum"
                % (width, height)
            )
        if current_size < HEADER_SIZE:
            raise CdxlError(
                "chunk current_size=%d is smaller than the %d-byte header "
                "at offset %d" % (current_size, HEADER_SIZE, offset)
            )
        if offset + current_size > len(buf):
            raise CdxlError(
                "truncated CDXL chunk at offset %d: header claims %d bytes "
                "but only %d remain in the stream"
                % (offset, current_size, len(buf) - offset)
            )

        if first_width is None:
            first_width, first_height = width, height

        if fmt == CHUNKY:
            if encoding == ENCODING_HAM:
                raise CdxlError("HAM encoding cannot be combined with chunky format")
            if bpp == 24:
                image_bytes = width * height * 3
            else:
                if not 1 <= bpp <= 8:
                    raise CdxlError(
                        "unsupported chunky bpp=%d at offset %d" % (bpp, offset)
                    )
                image_bytes = width * height
        else:
            if bpp <= 0 or bpp > 8:
                raise CdxlError(
                    "unsupported bitplane count bpp=%d at offset %d"
                    % (bpp, offset)
                )
            if encoding == ENCODING_HAM and bpp not in (6, 8):
                raise CdxlError(
                    "HAM decoding requires 6 or 8 bitplanes, got bpp=%d "
                    "at offset %d" % (bpp, offset)
                )
            image_bytes = height * bpp * _row_byte_width(width)

        # The chunk must contain header + palette + video + audio; any
        # surplus is chunk padding up to current_size.
        needed = HEADER_SIZE + palette_size + image_bytes + audio_size
        if needed > current_size:
            raise CdxlError(
                "CDXL chunk at offset %d is too small: header+palette+"
                "image+audio need %d bytes but current_size=%d"
                % (offset, needed, current_size)
            )

        chunk = buf[offset:offset + current_size]
        palette = parse_palette(chunk[HEADER_SIZE:], palette_size)

        video_start = HEADER_SIZE + palette_size
        video = chunk[video_start:video_start + image_bytes]
        # Audio is accounted for by length only (the CLI reports bytes);
        # the bounds check above guarantees the slice is complete.
        audio_start = video_start + image_bytes
        _audio = chunk[audio_start:audio_start + audio_size]

        if fmt == CHUNKY:
            rgb = _decode_chunky(video, width, height, bpp, palette)
        elif encoding == ENCODING_HAM:
            values = _assemble_planar_values(video, width, height, bpp, fmt)
            rgb = _decode_ham(values, width, height, palette, bpp)
        else:
            values = _assemble_planar_values(video, width, height, bpp, fmt)
            rgb = _decode_indexed_rgb(values, width, height, palette)

        frame_crc = "%08x" % (zlib.crc32(rgb) & 0xFFFFFFFF)
        frames.append({
            "frame_number": frame_number,
            "width": width,
            "height": height,
            "bpp": bpp,
            "encoding": "HAM" if encoding == ENCODING_HAM else "RGB",
            "format": FORMAT_NAMES[fmt],
            "audio_bytes": audio_size,
            "first_pixel": [rgb[0], rgb[1], rgb[2]],
            "crc32": frame_crc,
        })

        stream_rgb.extend(rgb)
        total_audio_bytes += audio_size
        if audio_size > 0 and stereo:
            any_stereo_audio = True

        offset += current_size

    if not frames:
        raise CdxlError("no CDXL frames found in input")

    if total_audio_bytes == 0:
        audio_channels = 0
    elif any_stereo_audio:
        audio_channels = 2
    else:
        audio_channels = 1

    stream_crc = "%08x" % (zlib.crc32(bytes(stream_rgb)) & 0xFFFFFFFF)

    return {
        "frame_count": len(frames),
        "width": first_width,
        "height": first_height,
        "audio_channels": audio_channels,
        "total_audio_bytes": total_audio_bytes,
        "frames": frames,
        "crc32": stream_crc,
    }
