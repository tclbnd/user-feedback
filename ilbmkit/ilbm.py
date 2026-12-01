"""Amiga IFF ILBM (``FORM ILBM``) planar image decoder.

Implements the EA IFF 85 container rules and the Amiga ILBM bitmap format
(OCS/ECS/AGA extensions):

* word-aligned IFF chunks with odd-size padding;
* interleaved bitplane scan lines with byte-packed rows (odd widths are
  supported, only the real ``width`` pixels are read);
* ``ByteRun1`` (PackBits-style) BODY decompression;
* BMHD masking types: mask plane (``masking == 1``, one extra interleaved
  plane per scan line) and transparent colour number (``masking == 2``);
* CMAP palette and CAMG mode flags for ``EHB`` (0x0080), ``HAM6`` and
  ``HAM8`` (HAM flag 0x0800, distinguished by the plane count);
* strict validation of framing, parameters and truncated payloads.

The public entry point is :func:`parse`, which returns the JSON-serialisable
summary documented in ``README.md``.
"""

import struct
import zlib

__all__ = [
    "IlbmError",
    "parse",
    "byterun1_decompress",
    "decode_planar",
    "CAMG_HAM",
    "CAMG_EHB",
]


class IlbmError(ValueError):
    """Raised when an ILBM stream is malformed or uses unsupported features."""


# ---------------------------------------------------------------------------
# Constants (EA IFF 85 / Amiga ILBM and graphics/view.h mode flags)
# ---------------------------------------------------------------------------

FORM_MAGIC = b"FORM"
ILBM_TYPE = b"ILBM"

BMHD_SIZE = 20

COMPRESSION_NONE = 0
COMPRESSION_BYTERUN1 = 1

MASK_NONE = 0              # mskNone: rectangular, fully opaque
MASK_PLANE = 1             # mskHasMask: extra mask plane per scan line
MASK_TRANSPARENT = 2       # mskHasTransparentColor: transparentColor index
MASK_LASSO = 3             # mskHasLasso: parsed/accepted, no extra plane

CAMG_EHB = 0x0080          # EXTRA_HALFBRITE
CAMG_HAM = 0x0800          # HOLD_AND_MODIFY

MODE_INDEXED = "indexed"
MODE_EHB = "ehb"
MODE_HAM6 = "ham6"
MODE_HAM8 = "ham8"


# ---------------------------------------------------------------------------
# ByteRun1 decompression (the ILBM compression scheme, identical in wire
# format to Apple PackBits)
# ---------------------------------------------------------------------------

def byterun1_decompress(src: bytes) -> bytes:
    """Decompress a ByteRun1 stream.

    Each packet starts with a signed byte ``n``::

        0 <= n <= 127  -> copy the next ``n + 1`` literal bytes;
        -127 <= n <= -1 -> repeat the next byte ``1 - n`` times;
        n == -128 (0x80) -> no-op.

    Truncated packets raise :class:`IlbmError`.
    """
    if not isinstance(src, (bytes, bytearray)):
        raise IlbmError("ByteRun1 input must be bytes")
    data = bytes(src)
    out = bytearray()
    i = 0
    total = len(data)
    while i < total:
        opcode = data[i]
        i += 1
        if opcode < 0x80:
            # Literal run: opcode + 1 bytes follow.
            count = opcode + 1
            end = i + count
            if end > total:
                raise IlbmError(
                    f"truncated ByteRun1 literal run: need {count} bytes "
                    f"at offset {i}, only {total - i} available"
                )
            out.extend(data[i:end])
            i = end
        elif opcode > 0x80:
            # RLE run: the single following byte is repeated 257 - opcode
            # times (opcode 0xff -> 2 repeats, 0x81 -> 128 repeats).
            count = 257 - opcode
            if i >= total:
                raise IlbmError(
                    "truncated ByteRun1 RLE run: missing repeated byte"
                )
            out.extend(bytes((data[i],)) * count)
            i += 1
        # opcode == 0x80 (-128): no-op packet.
    return bytes(out)


# ---------------------------------------------------------------------------
# IFF container parsing
# ---------------------------------------------------------------------------

def _chunk_name(cid: bytes) -> str:
    return cid.decode("ascii", "replace")


def _parse_form(buf: bytes):
    """Validate the top-level FORM and walk its word-aligned chunks.

    Returns ``(form_end, chunks)`` where ``chunks`` maps chunk id bytes to
    their payload bytes (the last occurrence wins, matching stream order).
    Bytes beyond the declared FORM size are ignored as permitted by IFF.
    """
    if len(buf) < 12:
        raise IlbmError("invalid FORM ILBM header: file is too short")
    if buf[0:4] != FORM_MAGIC:
        raise IlbmError("invalid FORM ILBM header: missing FORM magic")
    if buf[8:12] != ILBM_TYPE:
        raise IlbmError("invalid FORM ILBM header: form type is not ILBM")

    form_size = struct.unpack_from(">I", buf, 4)[0]
    # The size counts the 4-byte ILBM form type plus every sub-chunk.
    if form_size < 4:
        raise IlbmError("invalid FORM size: must include the ILBM type")
    form_end = 8 + form_size
    if form_end > len(buf):
        raise IlbmError(
            f"truncated FORM: declared size {form_size} ends at byte "
            f"{form_end}, file has {len(buf)} bytes"
        )

    chunks = {}
    pos = 12  # skip 'FORM' + size + 'ILBM'
    while pos + 8 <= form_end:
        cid = buf[pos : pos + 4]
        csize = struct.unpack_from(">I", buf, pos + 4)[0]
        data_start = pos + 8
        data_end = data_start + csize
        name = _chunk_name(cid)
        if data_end > form_end:
            raise IlbmError(
                f"truncated IFF chunk {name!r}: declares {csize} bytes but "
                f"only {form_end - data_start} remain inside the FORM"
            )
        chunks[cid] = bytes(buf[data_start:data_end])
        # IFF chunks are padded to an even (word) boundary with a zero byte.
        next_pos = data_end + (csize & 1)
        if next_pos > form_end:
            raise IlbmError(
                f"truncated IFF chunk {name!r}: missing odd-size padding byte"
            )
        pos = next_pos

    if pos < form_end:
        raise IlbmError(
            f"truncated IFF chunk header: {form_end - pos} trailing byte(s) "
            "before end of FORM"
        )
    return form_end, chunks


# ---------------------------------------------------------------------------
# Planar de-interleaving
# ---------------------------------------------------------------------------

def decode_planar(data: bytes, width: int, height: int, n_planes: int,
                  row_bytes: int, masking: int = MASK_NONE):
    """De-interleave a decoded BODY into per-row colour indices and mask bits.

    ILBM stores one scan line at a time: for every row the ``n_planes``
    colour planes follow each other, each ``row_bytes`` long.  With
    ``masking == MASK_PLANE`` an additional mask plane is appended after the
    colour planes of every scan line (a set bit means opaque).

    Returns ``(rows, masks)``: ``rows[y]`` is a list of ``width`` colour
    indices (bit plane ``p`` contributes ``1 << p``); ``masks[y]`` is a
    list of ``width`` bools, or ``None`` when there is no mask plane.
    The caller is responsible for ensuring ``data`` is long enough.
    """
    extra_planes = 1 if masking == MASK_PLANE else 0
    stride = (n_planes + extra_planes) * row_bytes

    rows = []
    masks = []
    for y in range(height):
        base = y * stride
        indices = [0] * width
        for p in range(n_planes):
            plane_off = base + p * row_bytes
            bit_value = 1 << p
            for x in range(width):
                byte = data[plane_off + (x >> 3)]
                if byte & (0x80 >> (x & 7)):
                    indices[x] |= bit_value
        rows.append(indices)

        if masking == MASK_PLANE:
            mask_off = base + n_planes * row_bytes
            mask_row = [
                bool(data[mask_off + (x >> 3)] & (0x80 >> (x & 7)))
                for x in range(width)
            ]
            masks.append(mask_row)
        else:
            masks.append(None)
    return rows, masks


def _expand_channel(value: int, bits: int) -> int:
    """Expand an ``bits``-wide channel value to 8 bits.

    Uses the standard full-range replication of the high bits
    (4 -> 8: ``(v << 4) | v``, so 15 maps to 255; 6 -> 8:
    ``(v << 2) | (v >> 4)``, so 63 maps to 255).
    """
    if bits >= 8:
        return value
    shift = 8 - bits
    return (value << shift) | (value >> (2 * bits - 8))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse(data: bytes) -> dict:
    """Parse an ``FORM ILBM`` byte string and return a summary dict.

    See the module docstring and ``README.md`` for the returned fields.
    Raises :class:`IlbmError` for any structural or semantic problem.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise IlbmError("input must be bytes")
    buf = bytes(data)

    _form_end, chunks = _parse_form(buf)

    bmhd = chunks.get(b"BMHD")
    cmap = chunks.get(b"CMAP")
    camg = chunks.get(b"CAMG")
    body = chunks.get(b"BODY")

    if bmhd is None or body is None:
        raise IlbmError("missing required ILBM chunks (BMHD and BODY)")
    if cmap is None:
        raise IlbmError("missing required CMAP palette chunk")
    if len(bmhd) < BMHD_SIZE:
        raise IlbmError(
            f"truncated BMHD chunk: need {BMHD_SIZE} bytes, got {len(bmhd)}"
        )
    if len(cmap) == 0 or len(cmap) % 3 != 0:
        raise IlbmError("invalid CMAP chunk: length must be a non-zero multiple of 3")

    (width, height, _x_origin, _y_origin, n_planes, masking, compression,
     _pad1, transparent_color, _x_aspect, _y_aspect,
     _page_width, _page_height) = struct.unpack_from(">HHhhBBBBHBBHH", bmhd, 0)

    if width <= 0 or height <= 0:
        raise IlbmError(f"invalid BMHD dimensions: width={width}, height={height}")
    if width > 65535 or height > 65535:
        raise IlbmError("invalid BMHD dimensions out of range")
    if not 1 <= n_planes <= 8:
        raise IlbmError(f"invalid BMHD nPlanes: {n_planes} (expected 1..8)")
    if masking > MASK_LASSO:
        raise IlbmError(f"unsupported BMHD masking type: {masking}")
    if compression not in (COMPRESSION_NONE, COMPRESSION_BYTERUN1):
        raise IlbmError(
            f"unsupported BMHD compression type: {compression} "
            "(only 0=uncompressed and 1=ByteRun1 are supported)"
        )

    camg_flags = 0
    if camg is not None:
        if len(camg) < 4:
            raise IlbmError("truncated CAMG chunk: need 4 bytes")
        camg_flags = struct.unpack_from(">I", camg, 0)[0]

    is_ham = bool(camg_flags & CAMG_HAM)
    is_ehb = bool(camg_flags & CAMG_EHB)
    if is_ham and is_ehb:
        raise IlbmError(
            f"conflicting CAMG mode flags 0x{camg_flags:08x}: "
            "HAM and EHB cannot be enabled together"
        )
    if is_ham:
        if n_planes == 6:
            mode = MODE_HAM6
        elif n_planes == 8:
            mode = MODE_HAM8
        else:
            raise IlbmError(
                f"HAM mode requires 6 planes (HAM6) or 8 planes (HAM8), "
                f"got nPlanes={n_planes}"
            )
    elif is_ehb:
        if n_planes != 6:
            raise IlbmError(
                f"EHB (Extra Half-Brite) requires 6 bitplanes, got nPlanes={n_planes}"
            )
        mode = MODE_EHB
    else:
        mode = MODE_INDEXED

    palette = [
        (cmap[i], cmap[i + 1], cmap[i + 2])
        for i in range(0, len(cmap), 3)
    ]

    def palette_color(index: int):
        if index < 0 or index >= len(palette):
            raise IlbmError(
                f"palette index {index} out of range: CMAP provides "
                f"{len(palette)} colours"
            )
        return palette[index]

    # ---- BODY decompression and size validation -------------------------
    if compression == COMPRESSION_BYTERUN1:
        try:
            raw = byterun1_decompress(body)
        except IlbmError:
            raise
        except Exception as exc:  # defensive: malformed stream
            raise IlbmError(f"ByteRun1 decompression failed: {exc}") from exc
    else:
        raw = body

    row_bytes = (width + 7) // 8  # each plane row is byte padded
    planes_per_row = n_planes + (1 if masking == MASK_PLANE else 0)
    expected_size = height * planes_per_row * row_bytes
    if len(raw) < expected_size:
        kind = "compressed" if compression == COMPRESSION_BYTERUN1 else "BODY"
        raise IlbmError(
            f"truncated {kind} payload: need {expected_size} planar bytes "
            f"(width={width}, height={height}, planes={n_planes}, "
            f"masking={masking}, row_bytes={row_bytes}), got {len(raw)}"
        )

    rows, _masks = decode_planar(
        raw, width, height, n_planes, row_bytes, masking
    )

    # ---- Render to RGB24, streaming the CRC and the first row ------------
    crc = 0
    first_row = None

    for y, indices in enumerate(rows):
        line = bytearray()

        if mode == MODE_INDEXED:
            for index in indices:
                r, g, b = palette_color(index)
                line.extend((r, g, b))

        elif mode == MODE_EHB:
            # Six planes yield 64 colour numbers.  Numbers 0..31 address the
            # 32 EHB registers; numbers 32..63 select the same register with
            # every 8-bit component halved (Extra Half-Brite).
            for index in indices:
                r, g, b = palette_color(index & 0x1F)
                if index & 0x20:
                    r >>= 1
                    g >>= 1
                    b >>= 1
                line.extend((r, g, b))

        elif mode == MODE_HAM6:
            # 6-bit code: top 2 bits command, low 4 bits data.  The hold
            # colour restarts from palette entry 0 at every scan line.
            current = list(palette[0])
            for index in indices:
                command = (index >> 4) & 0x03
                value = index & 0x0F
                if command == 0:
                    current = list(palette_color(value))
                elif command == 1:
                    current[0] = _expand_channel(value, 4)
                elif command == 2:
                    current[1] = _expand_channel(value, 4)
                else:
                    current[2] = _expand_channel(value, 4)
                line.extend(current)

        else:  # MODE_HAM8
            # 8-bit code: top 2 bits command, low 6 bits data.  AGA HAM8
            # modifies 8-bit channels with 6-bit data expanded to 8 bits.
            current = list(palette[0])
            for index in indices:
                command = index >> 6
                value = index & 0x3F
                if command == 0:
                    current = list(palette_color(value))
                elif command == 1:
                    current[0] = _expand_channel(value, 6)
                elif command == 2:
                    current[1] = _expand_channel(value, 6)
                else:
                    current[2] = _expand_channel(value, 6)
                line.extend(current)

        crc = zlib.crc32(bytes(line), crc)
        if y == 0:
            first_row = [
                [line[i * 3 + channel] for channel in range(3)]
                for i in range(min(8, width))
            ]

    return {
        "width": width,
        "height": height,
        "n_planes": n_planes,
        "compression": "none" if compression == COMPRESSION_NONE else "byterun1",
        "masking": masking,
        "transparent_color": (
            transparent_color if masking == MASK_TRANSPARENT else None
        ),
        "mode": mode,
        "palette_colors": len(palette),
        "pixels": width * height,
        "first_row": first_row,
        "picture_crc32": f"{crc & 0xFFFFFFFF:08x}",
    }
