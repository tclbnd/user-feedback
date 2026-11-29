"""DICOM (.dcm) medical image decoder.

Implements the subset of DICOM PS3.5 / PS3.10 / PS3.3 needed to read
uncompressed Part 10 files:

* the 128-byte preamble + ``DICM`` magic and the group ``0002`` File Meta
  Information (always Explicit VR Little Endian, PS3.10 7.1);
* the three uncompressed transfer syntaxes
  (Explicit VR LE ``1.2.840.10008.1.2.1``, Implicit VR LE
  ``1.2.840.10008.1.2`` and Explicit VR BE ``1.2.840.10008.1.2.2``);
* fixed- and undefined-length ``SQ`` sequences with nested items, item and
  sequence delimitation items (PS3.5 7.5);
* bit-field extraction with signed extension driven by BitsAllocated /
  BitsStored / HighBit / PixelRepresentation (PS3.3 C.7.1.1.1);
* Modality LUT rescale (RescaleSlope / RescaleIntercept) and the PS3.3
  C.11.2.1.2 linear VOI window (multi-valued WindowCenter/Width take their
  first value, including the ``WindowWidth == 1`` special case);
* ``MONOCHROME1`` / ``MONOCHROME2`` grayscale and interleaved / planar
  ``RGB`` rendering to row-major ``RGB24`` bytes.
"""
import struct
import zlib

PREAMBLE_SIZE = 128
DICM_MAGIC = b"DICM"

# Transfer syntax UIDs (PS3.6 A.1).
TS_EXPLICIT_LE = "1.2.840.10008.1.2.1"
TS_IMPLICIT_LE = "1.2.840.10008.1.2"
TS_EXPLICIT_BE = "1.2.840.10008.1.2.2"

# DICOM tags used by the decoder.
TAG_META_LENGTH = (0x0002, 0x0000)
TAG_TRANSFER_SYNTAX = (0x0002, 0x0010)
TAG_PHOTOMETRIC = (0x0028, 0x0004)
TAG_SAMPLES_PER_PIXEL = (0x0028, 0x0002)
TAG_ROWS = (0x0028, 0x0010)
TAG_COLUMNS = (0x0028, 0x0011)
TAG_BITS_ALLOCATED = (0x0028, 0x0100)
TAG_BITS_STORED = (0x0028, 0x0101)
TAG_HIGH_BIT = (0x0028, 0x0102)
TAG_PIXEL_REPRESENTATION = (0x0028, 0x0103)
TAG_PLANAR_CONFIGURATION = (0x0028, 0x0006)
TAG_WINDOW_CENTER = (0x0028, 0x1050)
TAG_WINDOW_WIDTH = (0x0028, 0x1051)
TAG_RESCALE_INTERCEPT = (0x0028, 0x1052)
TAG_RESCALE_SLOPE = (0x0028, 0x1053)
TAG_PIXEL_DATA = (0x7FE0, 0x0010)

TAG_ITEM = (0xFFFE, 0xE000)
TAG_ITEM_DELIMITER = (0xFFFE, 0xE00D)
TAG_SEQUENCE_DELIMITER = (0xFFFE, 0xE0DD)

UNDEFINED_LENGTH = 0xFFFFFFFF

# VRs whose value field is preceded by a 16-bit reserved word (PS3.5 7.1.2).
_LONG_VRS = frozenset(("OB", "OD", "OF", "OL", "OW", "SQ", "UC", "UN", "UR", "UT"))

# Common sequence tags, used to recognise SQ elements under Implicit VR
# (where the VR is not encoded on the wire, PS3.5 10.3.1).
_IMPLICIT_SQ_TAGS = frozenset(
    (
        (0x0008, 0x1110),  # Referenced Study Sequence
        (0x0008, 0x1111),  # Referenced Performed Procedure Step Sequence
        (0x0008, 0x1115),  # Referenced Series Sequence
        (0x0008, 0x1120),  # Referenced Patient Sequence
        (0x0008, 0x1125),  # Referenced Visit Sequence
        (0x0008, 0x1140),  # Referenced Image Sequence
        (0x0008, 0x2112),  # Source Image Sequence
        (0x0020, 0x9165),  # Dimension Index Sequence
        (0x0028, 0x0910),  # Pixel Value Transformation Sequence (modality LUT)
        (0x0028, 0x0911),  # Modality LUT Sequence
        (0x0028, 0x3000),  # Modality LUT Sequence (legacy)
        (0x0028, 0x3010),  # VOI LUT Sequence
        (0x0040, 0x0275),  # Request Attributes Sequence
        (0x0054, 0x0220),  # View Code Sequence
        (0x2050, 0x0500),  # Presentation LUT Sequence
        (0x300A, 0x00B6),  # Referenced Beam Sequence
        (0x300C, 0x000A),  # Referenced RT Plan Sequence
    )
)


class DcmError(ValueError):
    pass


class _Reader:
    """Cursor over the DICOM byte stream with a selectable byte order."""

    def __init__(self, data, offset, big_endian=False):
        self.data = data
        self.pos = offset
        self.end = len(data)
        self.prefix = ">" if big_endian else "<"

    def need(self, n):
        if self.pos + n > self.end:
            raise DcmError("truncated DICOM file")

    def read(self, n):
        self.need(n)
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def read_tag(self):
        # Group/element numbers are always 2 x 16-bit words in stream order.
        group, element = struct.unpack_from(self.prefix + "HH", self.data, self._advance(4))
        return group, element

    def read_u16(self):
        (value,) = struct.unpack_from(self.prefix + "H", self.data, self._advance(2))
        return value

    def read_u32(self):
        (value,) = struct.unpack_from(self.prefix + "I", self.data, self._advance(4))
        return value

    def _advance(self, n):
        self.need(n)
        pos = self.pos
        self.pos += n
        return pos

    def read_header(self, implicit):
        """Read one data-element header; returns (tag, vr, length)."""
        tag = self.read_tag()
        if implicit:
            return tag, None, self.read_u32()
        vr = self.read(2).decode("ascii", "replace")
        if vr in _LONG_VRS:
            self.read(2)  # reserved 0x0000
            length = self.read_u32()
        else:
            length = self.read_u16()
        return tag, vr, length


def _is_sq(tag, vr, length):
    """Identify a sequence element under both explicit and implicit VR."""
    if vr == "SQ":
        return True
    if vr is not None:
        return False
    # Implicit VR carries no VR byte. An undefined-length element is a
    # sequence unless it is the PixelData tag (encapsulated pixel fragments);
    # fixed-length sequences are recognised via the data-dictionary set.
    if length == UNDEFINED_LENGTH:
        return tag != TAG_PIXEL_DATA
    return tag in _IMPLICIT_SQ_TAGS


def _skip_sequence(rd, length):
    """Skip an SQ value, handling defined- and undefined-length encodings."""
    if length != UNDEFINED_LENGTH:
        rd.read(length)
        return
    while True:
        tag = rd.read_tag()
        item_len = rd.read_u32()
        if tag == TAG_SEQUENCE_DELIMITER:
            return
        if tag != TAG_ITEM:
            raise DcmError("malformed sequence: expected item")
        if item_len == UNDEFINED_LENGTH:
            _skip_dataset_until(rd, TAG_ITEM_DELIMITER)
        else:
            rd.read(item_len)


def _skip_dataset_until(rd, stop_tag):
    """Skip dataset items until ``stop_tag`` (item delimiter) is consumed."""
    while True:
        tag, vr, length = rd.read_header(rd.implicit)
        if tag == stop_tag:
            return
        if tag[0] == 0xFFFE:  # defensive: any stray delimitation marker
            if length != UNDEFINED_LENGTH:
                rd.read(length)
            continue
        if _is_sq(tag, vr, length):
            _skip_sequence(rd, length)
        elif length == UNDEFINED_LENGTH:
            _skip_encapsulated(rd)
        else:
            rd.read(length)


def _skip_encapsulated(rd):
    """Concatenate fragments of an undefined-length pixel-data element."""
    chunks = []
    while True:
        tag = rd.read_tag()
        length = rd.read_u32()
        if tag == TAG_SEQUENCE_DELIMITER:
            return b"".join(chunks)
        if tag not in (TAG_ITEM, TAG_ITEM_DELIMITER):
            raise DcmError("malformed encapsulated pixel data")
        if tag == TAG_ITEM_DELIMITER:
            continue
        # First item (basic offset table) is carried as an ordinary fragment;
        # for uncompressed single-frame data its contents are irrelevant.
        chunks.append(rd.read(length))


def _decode_ds(payload):
    """Decode a DS (decimal string) multi-value, first value as float."""
    text = payload.decode("ascii", "replace").strip()
    first = text.split("\\", 1)[0].strip()
    if not first:
        return None
    return float(first)


def _decode_text(payload):
    return payload.decode("ascii", "replace").strip().rstrip("\x00").strip()


def _store(values, tag, vr, payload, prefix="<"):
    if tag == TAG_TRANSFER_SYNTAX:
        values[tag] = _decode_text(payload)
    elif tag == TAG_PHOTOMETRIC:
        values[tag] = _decode_text(payload)
    elif tag in (
        TAG_SAMPLES_PER_PIXEL,
        TAG_ROWS,
        TAG_COLUMNS,
        TAG_BITS_ALLOCATED,
        TAG_BITS_STORED,
        TAG_HIGH_BIT,
        TAG_PIXEL_REPRESENTATION,
        TAG_PLANAR_CONFIGURATION,
    ):
        values[tag] = struct.unpack(prefix + "H", payload[:2])[0]
    elif tag in (TAG_WINDOW_CENTER, TAG_WINDOW_WIDTH):
        values[tag] = _decode_ds(payload)
    elif tag in (TAG_RESCALE_INTERCEPT, TAG_RESCALE_SLOPE):
        values[tag] = _decode_ds(payload)


def _parse_meta(data):
    """Parse group 0002, which is always Explicit VR Little Endian."""
    rd = _Reader(data, PREAMBLE_SIZE + 4, big_endian=False)
    values = {}
    while rd.pos < rd.end:
        header_pos = rd.pos
        tag, vr, length = rd.read_header(implicit=False)
        if tag[0] != 0x0002:
            # Reached the main dataset: hand the unconsumed header back.
            rd.pos = header_pos
            break
        payload = rd.read(length)
        _store(values, tag, vr, payload)
    return rd.pos, values


def _parse_dataset(rd, values, seq_counter):
    """Parse a top-level dataset, skipping SQ contents and capturing pixels."""
    pixel_payload = None
    while rd.pos < rd.end:
        tag, vr, length = rd.read_header(rd.implicit)
        if tag[0] == 0xFFFE:  # delimitation markers at dataset level
            if length != UNDEFINED_LENGTH:
                rd.read(length)
            if tag == TAG_SEQUENCE_DELIMITER:
                break
            continue
        if _is_sq(tag, vr, length):
            seq_counter[0] += 1
            _skip_sequence(rd, length)
            continue
        if tag == TAG_PIXEL_DATA:
            if length == UNDEFINED_LENGTH:
                pixel_payload = _skip_encapsulated(rd)
            else:
                pixel_payload = rd.read(length)
            continue
        payload = rd.read(length) if length != UNDEFINED_LENGTH else _skip_encapsulated(rd)
        _store(values, tag, vr, payload, rd.prefix)
    return pixel_payload


def _extract_stored_samples(payload, n, bits_allocated, bits_stored, high_bit, signed, big_endian):
    """Extract n channel samples, applying the PS3.3 bit-field semantics."""
    if bits_allocated == 8:
        if signed:
            raw = list(struct.unpack("<%db" % n, payload[:n]))
        else:
            raw = list(payload[:n])
    elif bits_allocated == 16:
        fmt = "h" if signed else "H"
        need = n * 2
        if len(payload) < need:
            raise DcmError("pixel data shorter than declared image geometry")
        raw = list(struct.unpack((">" if big_endian else "<") + str(n) + fmt, payload[:need]))
    elif bits_allocated == 32:
        fmt = "i" if signed else "I"
        need = n * 4
        if len(payload) < need:
            raise DcmError("pixel data shorter than declared image geometry")
        raw = list(struct.unpack((">" if big_endian else "<") + str(n) + fmt, payload[:need]))
    else:
        raise DcmError("unsupported BitsAllocated: %d" % bits_allocated)

    if bits_allocated == 8 and len(payload) < n:
        raise DcmError("pixel data shorter than declared image geometry")

    if bits_stored == bits_allocated and high_bit == bits_allocated - 1:
        # Canonical packing: struct already honoured PixelRepresentation.
        return raw

    # General case (PS3.3 C.7.1.1.1): isolate the stored bit field between
    # high unused bits and low padding, shift it to the low bits, then
    # sign-extend from the most-significant stored bit. The container is
    # masked to its allocated width first so an arithmetic (signed) right
    # shift cannot drag sign bits into the stored field.
    shift = high_bit - (bits_stored - 1)
    container_mask = (1 << bits_allocated) - 1
    field_mask = (1 << bits_stored) - 1
    sign_bit = 1 << (bits_stored - 1)
    out = []
    for value in raw:
        field = ((value & container_mask) >> shift) & field_mask
        if signed and (field & sign_bit):
            field -= 1 << bits_stored  # sign-extend the stored bit field
        out.append(field)
    return out


def _render_grayscale(stored, window_center, window_width, intercept, slope,
                      bits_stored, signed, monochrome1):
    """Apply rescale + linear VOI window and map to 8-bit display values."""
    n = len(stored)
    modality = [v * slope + intercept for v in stored]

    if window_width is not None and window_center is not None:
        if window_width == 1:
            # PS3.3 C.11.2.1.2 special case: binary output around the center.
            gray = [0 if v < window_center else 255 for v in modality]
        else:
            # PS3.3 C.11.2.1.2 linear VOI LUT function.
            center_minus_half = window_center - 0.5
            half_width = (window_width - 1) / 2.0
            lower = center_minus_half - half_width
            upper = center_minus_half + half_width
            denom = window_width - 1
            gray = []
            for v in modality:
                if v <= lower:
                    y = 0.0
                elif v > upper:
                    y = 255.0
                else:
                    y = ((v - center_minus_half) / denom + 0.5) * 255.0
                gray.append(int(y + 0.5))
    else:
        # No VOI window: scale linearly over the full BitsStored value range
        # (after modality rescale), per the package README contract.
        lo = (-(1 << (bits_stored - 1))) if signed else 0
        hi = (1 << (bits_stored - 1)) - 1 if signed else (1 << bits_stored) - 1
        lo_r = lo * slope + intercept
        hi_r = hi * slope + intercept
        if hi_r == lo_r:
            gray = [0] * n
        else:
            span = hi_r - lo_r
            gray = []
            for v in modality:
                if v <= lo_r:
                    y = 0.0
                elif v >= hi_r:
                    y = 255.0
                else:
                    y = ((v - lo_r) / span) * 255.0
                gray.append(int(y + 0.5))

    if monochrome1:
        gray = [255 - v for v in gray]
    return gray


def _build_rgb24(samples, width, height, photometric, planar):
    n = width * height
    rgb = bytearray(n * 3)
    if photometric == "RGB":
        if planar == 1:
            r_plane, g_plane, b_plane = samples[0:n], samples[n:2 * n], samples[2 * n:3 * n]
            for i in range(n):
                rgb[3 * i] = max(0, min(255, r_plane[i]))
                rgb[3 * i + 1] = max(0, min(255, g_plane[i]))
                rgb[3 * i + 2] = max(0, min(255, b_plane[i]))
        else:
            for i in range(n):
                rgb[3 * i] = max(0, min(255, samples[3 * i]))
                rgb[3 * i + 1] = max(0, min(255, samples[3 * i + 1]))
                rgb[3 * i + 2] = max(0, min(255, samples[3 * i + 2]))
    else:  # grayscale: replicate the single channel
        for i in range(n):
            rgb[3 * i] = rgb[3 * i + 1] = rgb[3 * i + 2] = samples[i]
    return bytes(rgb)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < PREAMBLE_SIZE + 4:
        raise DcmError("truncated DICOM file")
    data = bytes(data)
    if data[PREAMBLE_SIZE : PREAMBLE_SIZE + 4] != DICM_MAGIC:
        raise DcmError("missing DICM prefix")

    meta_end, meta = _parse_meta(data)
    transfer_syntax = meta.get(TAG_TRANSFER_SYNTAX, TS_IMPLICIT_LE)
    if transfer_syntax == TS_EXPLICIT_BE:
        big_endian, implicit = True, False
    elif transfer_syntax == TS_IMPLICIT_LE:
        big_endian, implicit = False, True
    elif transfer_syntax in (TS_EXPLICIT_LE, ""):
        big_endian, implicit = False, False
    else:
        raise DcmError("unsupported transfer syntax: %s" % transfer_syntax)

    rd = _Reader(data, meta_end, big_endian=big_endian)
    rd.implicit = implicit
    values = {}
    seq_counter = [0]
    pixel_payload = _parse_dataset(rd, values, seq_counter)

    for required in (TAG_ROWS, TAG_COLUMNS, TAG_BITS_ALLOCATED, TAG_BITS_STORED, TAG_HIGH_BIT):
        if required not in values:
            raise DcmError("missing required tag %s" % (required,))
    if pixel_payload is None:
        raise DcmError("missing PixelData tag (7FE0,0010)")

    width = values[TAG_COLUMNS]
    height = values[TAG_ROWS]
    bits_allocated = values[TAG_BITS_ALLOCATED]
    bits_stored = values[TAG_BITS_STORED]
    high_bit = values[TAG_HIGH_BIT]
    signed = values.get(TAG_PIXEL_REPRESENTATION, 0) == 1
    photometric = values.get(TAG_PHOTOMETRIC, "")
    samples_per_pixel = values.get(TAG_SAMPLES_PER_PIXEL, 1)
    planar = values.get(TAG_PLANAR_CONFIGURATION, 0)
    slope = values.get(TAG_RESCALE_SLOPE, 1.0)
    intercept = values.get(TAG_RESCALE_INTERCEPT, 0.0)
    if slope is None:
        slope = 1.0
    if intercept is None:
        intercept = 0.0
    window_center = values.get(TAG_WINDOW_CENTER)
    window_width = values.get(TAG_WINDOW_WIDTH)

    n = width * height
    total_samples = n * samples_per_pixel
    stored = _extract_stored_samples(
        pixel_payload, total_samples, bits_allocated, bits_stored, high_bit,
        signed, big_endian,
    )

    if photometric in ("MONOCHROME1", "MONOCHROME2"):
        gray = _render_grayscale(
            stored, window_center, window_width, intercept, slope,
            bits_stored, signed, photometric == "MONOCHROME1",
        )
        rgb24 = _build_rgb24(gray, width, height, photometric, 0)
    elif photometric == "RGB":
        rgb24 = _build_rgb24(stored, width, height, photometric, planar)
    else:
        raise DcmError("unsupported PhotometricInterpretation: %r" % photometric)

    first_row = [
        [rgb24[3 * i], rgb24[3 * i + 1], rgb24[3 * i + 2]]
        for i in range(min(8, width))
    ]

    return {
        "width": width,
        "height": height,
        "transfer_syntax": transfer_syntax,
        "photometric": photometric,
        "bits_allocated": bits_allocated,
        "bits_stored": bits_stored,
        "signed": signed,
        "sequences": seq_counter[0],
        "pixels": n,
        "first_row": first_row,
        "picture_crc32": f"{zlib.crc32(rgb24) & 0xFFFFFFFF:08x}",
    }
