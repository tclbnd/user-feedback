"""Scitex Continuous Tone (``.sct``) prepress image decoder.

The on-disk layout implemented here follows the Scitex CT convention used by
ImageMagick's ``coders/sct.c`` and the contract documented in ``README.md``:

* A fixed 2048-byte header made of a 1024-byte control block followed by a
  1024-byte parameter block.
* Control block: an 80-byte job/comment string at offset 0 and the two-byte
  file type ``b"CT"`` at offset 80 (``b"LW"`` and anything else is rejected).
* Parameter block:
    - ``u16be`` active separation count at offset 0;
    - ``u16be`` big-endian separation bitmask at offset 2;
    - four right-aligned ASCII fields (space padded, NUL terminated):
        * ``pb[4:18]``   physical height in ``units`` (``%.4f``);
        * ``pb[18:32]``  physical width  in ``units`` (``%.4f``);
        * ``pb[32:44]``  pixel height (number of scanlines);
        * ``pb[44:56]``  pixel width  (samples per scanline);
    - a units marker starting at ``pb[56]``: an ASCII token (``mm``/``inch``
      and aliases) or a binary code (``0`` = mm, ``1`` = inch); an all-zero
      slot defaults to millimetres.
* Raster data immediately follows the header.  It is organised as
  *scanline-interleaved channel planes*: for every scanline from top to
  bottom, the channel rows are stored consecutively in mask bit order
  (``R,G,B`` for RGB, ``C,M,Y,K`` for CMYK, one plane for grayscale), each
  row holding ``width`` 8-bit samples.  Trailing sector padding is ignored;
  a short plane stream is a truncation error.

Rendering always produces top-down 8-bit ``RGB24`` bytes.  RGB samples are
mapped directly, a single grayscale plane is expanded to ``[V, V, V]`` and
CMYK separations are restored with the Scitex inverted ink-density rule
(stored bytes are inverted ink density: ``ink = 255 - stored``, then the
subtractive CMYK->RGB mixture with the black separation).
"""

from __future__ import annotations

import math
import struct
import zlib

HEADER_SIZE = 2048
CONTROL_BLOCK_SIZE = 1024
PARAMETER_BLOCK_SIZE = 1024
MAGIC = b"CT"

COMMENT_SIZE = 80
MAGIC_OFFSET = 80

# Parameter-block field slices (offsets relative to the parameter block).
P_SEP_COUNT = slice(0, 2)
P_SEP_MASK = slice(2, 4)
P_PHYS_HEIGHT = slice(4, 18)
P_PHYS_WIDTH = slice(18, 32)
P_HEIGHT = slice(32, 44)
P_WIDTH = slice(44, 56)
P_UNITS = slice(56, 96)

# separation count -> (canonical mask, colourspace)
_COLORSPACES = {
    1: (0x0001, "gray"),
    3: (0x0007, "rgb"),
    4: (0x000F, "cmyk"),
}

_MM_TOKENS = {b"mm", b"m", b"mm.", b"millimeter", b"millimeters"}
_INCH_TOKENS = {b"inch", b"in", b"i", b"in.", b"inches"}


class SctError(ValueError):
    """Raised when an ``.sct`` file is malformed or unsupported."""


def _decode_text(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("latin-1").strip()


def _parse_number(raw: bytes, *, integer: bool, what: str) -> float | int:
    text = _decode_text(raw)
    if not text:
        raise SctError(f"missing {what} dimension in parameter block")
    try:
        if integer:
            # Accept an integral ASCII value (possibly surrounded by spaces).
            value = int(text, 10)
        else:
            value = float(text)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SctError(f"malformed {what} dimension: {text!r}") from exc
    if integer:
        if value <= 0:
            raise SctError(f"non-positive {what} dimension: {value}")
        return value
    if not math.isfinite(value) or value <= 0:
        raise SctError(f"non-positive {what} dimension: {text!r}")
    return value


def _parse_units(pb: bytes) -> str:
    """Return ``"mm"`` or ``"inch"``, validating the units marker."""
    slot = pb[P_UNITS]
    text = slot.split(b"\x00", 1)[0].strip()

    # Textual units field (right/left padded with spaces or NUL terminated).
    if text and all(0x20 <= b < 0x7F for b in text):
        token = text.lower()
        if token in _MM_TOKENS:
            return "mm"
        if token in _INCH_TOKENS:
            return "inch"
        raise SctError(f"invalid units identifier: {text.decode('latin-1')!r}")

    # Binary units code: byte at pb[56] or big-endian u16 at pb[56:58].
    code_byte = pb[56]
    code_u16 = struct.unpack(">H", pb[56:58])[0]
    if code_byte == 0 and code_u16 == 0:
        return "mm"  # default for legacy/zero-filled parameter blocks
    if code_byte == 1 or code_u16 == 1 or code_u16 == 0x0100:
        return "inch"
    raise SctError(f"invalid units code: {code_u16}")


def _cmyk_to_rgb(c: int, m: int, y: int, k: int) -> tuple[int, int, int]:
    """Restore RGB from Scitex inverted ink-density CMYK samples.

    Stored Scitex separations encode inverted ink density: ``255`` means no
    ink (paper) and ``0`` means full ink.  Invert to coverage and mix the
    subtractive primaries together with the black separation using the
    standard clamped additive rule used by the Scitex/ImageMagick decoder
    family.
    """
    c_ink = 255 - c
    m_ink = 255 - m
    y_ink = 255 - y
    k_ink = 255 - k

    r = 255 - min(255, c_ink + k_ink)
    g = 255 - min(255, m_ink + k_ink)
    b = 255 - min(255, y_ink + k_ink)
    return r, g, b


def parse(data: bytes) -> dict:
    """Decode a Scitex CT byte string into the ``README.md`` result contract."""
    if not isinstance(data, (bytes, bytearray)):
        raise SctError("input must be bytes")
    buf = bytes(data)

    if len(buf) < HEADER_SIZE:
        raise SctError("Scitex CT file shorter than 2048-byte header")

    # ---- control block -------------------------------------------------
    comment = buf[:COMMENT_SIZE].split(b"\x00", 1)[0].decode("latin-1").strip()
    if buf[MAGIC_OFFSET:MAGIC_OFFSET + 2] != MAGIC:
        raise SctError("invalid Scitex file type: expected b'CT' at offset 80")

    pb = buf[CONTROL_BLOCK_SIZE:CONTROL_BLOCK_SIZE + PARAMETER_BLOCK_SIZE]

    # ---- parameter block: separation identity --------------------------
    separations = struct.unpack(">H", pb[P_SEP_COUNT])[0]
    separations_mask = struct.unpack(">H", pb[P_SEP_MASK])[0]

    spec = _COLORSPACES.get(separations)
    if spec is None:
        raise SctError(
            f"unsupported separation count: {separations} "
            "(expected 1, 3 or 4)"
        )
    expected_mask, colorspace = spec
    if separations_mask != expected_mask:
        raise SctError(
            f"separations mask 0x{separations_mask:04x} does not match "
            f"{separations}-separation {colorspace} layout "
            f"(expected 0x{expected_mask:04x})"
        )

    units = _parse_units(pb)

    # ---- parameter block: dimensions ------------------------------------
    phys_height = _parse_number(pb[P_PHYS_HEIGHT], integer=False, what="physical height")
    phys_width = _parse_number(pb[P_PHYS_WIDTH], integer=False, what="physical width")
    height = _parse_number(pb[P_HEIGHT], integer=True, what="height")
    width = _parse_number(pb[P_WIDTH], integer=True, what="width")

    resolution_x = round(width / phys_width, 4)
    resolution_y = round(height / phys_height, 4)

    # ---- raster: scanline-interleaved channel planes --------------------
    plane_row_bytes = width
    scanline_bytes = separations * plane_row_bytes
    raster_size = height * scanline_bytes
    raster_start = HEADER_SIZE

    if len(buf) - raster_start < raster_size:
        raise SctError(
            f"truncated scanline planes: need {raster_size} raster bytes "
            f"for {width}x{height} with {separations} separations, "
            f"but only {max(0, len(buf) - raster_start)} available"
        )

    rgb = bytearray(width * height * 3)

    for y in range(height):
        line_offset = raster_start + y * scanline_bytes
        # One channel row per separation, in mask bit order.
        bands = [
            buf[line_offset + c * plane_row_bytes:
                line_offset + (c + 1) * plane_row_bytes]
            for c in range(separations)
        ]
        out_row = y * width * 3
        for x in range(width):
            if colorspace == "rgb":
                r, g, b = bands[0][x], bands[1][x], bands[2][x]
            elif colorspace == "gray":
                v = bands[0][x]
                r = g = b = v
            else:  # cmyk
                r, g, b = _cmyk_to_rgb(
                    bands[0][x], bands[1][x], bands[2][x], bands[3][x]
                )
            i = out_row + x * 3
            rgb[i] = r
            rgb[i + 1] = g
            rgb[i + 2] = b

    picture_crc32 = f"{zlib.crc32(bytes(rgb)) & 0xFFFFFFFF:08x}"

    first_count = min(8, width)
    first_row = [
        [rgb[x * 3], rgb[x * 3 + 1], rgb[x * 3 + 2]]
        for x in range(first_count)
    ]

    return {
        "comment": comment,
        "units": units,
        "colorspace": colorspace,
        "separations": separations,
        "separations_mask": separations_mask,
        "width": width,
        "height": height,
        "resolution_x": resolution_x,
        "resolution_y": resolution_y,
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": picture_crc32,
    }
