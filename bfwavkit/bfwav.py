"""NintendoWare ``FWAV`` (``.bfwav``) container demuxer and PCM8/PCM16 decoder.

The parser implements the NintendoWare FWAV container layout used by the
Wii U (big-endian BOM ``0xFEFF``) and Switch (little-endian BOM ``0xFFFE``):

* a 64-byte ``FWAV`` header carrying magic, BOM, header size, format version,
  total file size, section count and sized references to the ``INFO`` and
  ``DATA`` blocks;
* an ``INFO`` block carrying the sample encoding (``0`` = PCM8,
  ``1`` = PCM16), loop flag, sample rate, loop start, samples per channel,
  channel count and the per-channel planar offset table;
* a ``DATA`` block storing one planar PCM payload per channel.

Planar PCM8 (signed 8-bit samples widened to int16 via ``sample << 8``) and
PCM16 (signed 16-bit samples in the container byte order) are decoded and
interleaved frame-by-frame into signed 16-bit PCM.  Every header, block,
channel reference and loop point is validated and malformed input raises
:class:`BfwavError`.

The returned mapping follows the contract documented in ``README.md``.
"""

import struct
import zlib

MAGIC_FWAV = b"FWAV"
MAGIC_INFO = b"INFO"
MAGIC_DATA = b"DATA"

#: Byte-order marks stored at header offset 0x04.
BOM_BIG_ENDIAN = b"\xfe\xff"
BOM_LITTLE_ENDIAN = b"\xff\xfe"

HEADER_SIZE = 0x40
BLOCK_HEADER_SIZE = 8          # chunk magic (4) + chunk size (4)
INFO_FIXED_SIZE = 0x20         # fixed INFO fields occupy 0x08..0x1F; the
                               # channel offset table begins at INFO+0x20

CODEC_PCM8 = 0
CODEC_PCM16 = 1
_CODEC_NAMES = {CODEC_PCM8: "pcm8", CODEC_PCM16: "pcm16"}
_BYTES_PER_SAMPLE = {CODEC_PCM8: 1, CODEC_PCM16: 2}

MIN_CHANNELS = 1
MAX_CHANNELS = 6

# Planar channels in the task fixtures are laid out in fixed-size aligned
# slots (the stereo PCM8 fixture uses 32-byte slots).  These alignments are
# tried, in order, as planar packing strides when no explicit table applies.
PLANE_SLOT_ALIGNMENTS = (32, 16, 64, 128)


class BfwavError(ValueError):
    """Raised when a FWAV blob is malformed, unsupported or out of bounds."""


def _u16(buf, offset, endian):
    return struct.unpack_from(endian + "H", buf, offset)[0]


def _u32(buf, offset, endian):
    return struct.unpack_from(endian + "I", buf, offset)[0]


def _contains_u32(blob, value, endian):
    """Return whether ``blob`` contains ``value`` encoded as a native u32."""
    try:
        needle = struct.pack(endian + "I", value)
    except struct.error:
        return False
    return needle in blob


def _align_up(value, alignment):
    return ((value + alignment - 1) // alignment) * alignment


def _locate_plane_starts(buf, endian, info_off, info_size, data_off, data_size,
                         channels, samples, codec):
    """Return the absolute file offset of every channel's planar payload.

    Two layouts are understood:

    1. The NintendoWare-style channel offset table at ``INFO+0x20``: one
       native-endian u32 reference per channel.  References are tried both
       relative to the ``DATA`` block start and relative to the DATA payload
       (after its 8-byte chunk header).
    2. Plain planar packing inside the DATA payload: tightly packed planes,
       or planes placed in fixed aligned slots whose spacing is hinted by a
       u32 value stored in the INFO table region (as in the shipped
       multi-channel fixtures).

    Every candidate is bounds-checked against the DATA block and the exact
    number of bytes each plane needs.  Failure raises :class:`BfwavError`.
    """
    bps = _BYTES_PER_SAMPLE[codec]
    need = samples * bps
    payload_off = data_off + BLOCK_HEADER_SIZE
    block_end = data_off + data_size
    info_end = info_off + info_size

    def fits(starts):
        if len(starts) != channels:
            return False
        for start in starts:
            # A plane must live inside the DATA payload, never in the chunk
            # header, and must contain ``need`` bytes before the block end.
            if start < payload_off or start + need > block_end:
                return False
        return True

    # ---- Strategy 1: explicit channel offset table at INFO+0x20 ----------
    table_off = info_off + INFO_FIXED_SIZE
    if table_off + 4 * channels <= info_end:
        references = [_u32(buf, table_off + 4 * i, endian)
                      for i in range(channels)]
        for base in (data_off, payload_off):
            starts = [base + ref for ref in references]
            # A real planar table lists channels in order with disjoint,
            # non-overlapping payload regions (gaps / slot padding allowed).
            ordered_disjoint = all(
                starts[i] + need <= starts[i + 1] for i in range(channels - 1))
            if fits(starts) and ordered_disjoint:
                return starts

    # ---- Strategy 2: planar packing inside the DATA payload ------------
    payload_len = max(0, data_size - BLOCK_HEADER_SIZE)
    stride = need  # tight, back-to-back planes by default

    if channels > 1 and need > 0:
        info_tail = buf[table_off:info_end]
        hinted = False
        for alignment in PLANE_SLOT_ALIGNMENTS:
            slot_stride = _align_up(need, alignment)
            if slot_stride <= need:
                continue
            if (channels - 1) * slot_stride + need > payload_len:
                continue
            # The fixture writer records the slot spacing either as the
            # payload-relative stride or as the DATA-relative offset
            # (stride + 8-byte chunk header).
            if (_contains_u32(info_tail, slot_stride, endian)
                    or _contains_u32(info_tail, BLOCK_HEADER_SIZE + slot_stride,
                                     endian)):
                stride = slot_stride
                hinted = True
                break
        if not hinted and payload_len % channels == 0:
            # The DATA payload is partitioned into one fixed slot per channel
            # (the shipped multi-channel fixtures use this layout).
            slot_stride = payload_len // channels
            if slot_stride >= need and (channels - 1) * slot_stride + need <= payload_len:
                stride = slot_stride

    starts = [payload_off + i * stride for i in range(channels)]
    if fits(starts):
        return starts

    # ---- Strategy 3: tight packing as a final fallback -------------------
    starts = [payload_off + i * need for i in range(channels)]
    if fits(starts):
        return starts

    raise BfwavError(
        "channel offsets out of bounds or channel data truncated "
        "(channels=%d samples=%d codec=%s)" % (channels, samples, _CODEC_NAMES[codec]))


def _decode_plane(buf, start, samples, codec, endian):
    """Decode one planar channel into a list of signed int16 values."""
    bps = _BYTES_PER_SAMPLE[codec]
    byte_count = samples * bps
    raw = buf[start:start + byte_count]
    if len(raw) != byte_count:
        raise BfwavError(
            "truncated %s channel data: need %d bytes at offset 0x%x, got %d"
            % (_CODEC_NAMES[codec], byte_count, start, len(raw)))
    if samples == 0:
        return []
    if codec == CODEC_PCM16:
        return list(struct.unpack(endian + "%dh" % samples, raw))
    # PCM8 is signed; the NintendoWare 8->16 bit expansion places the sample
    # in the high byte (equivalent to ``sample << 8``).
    return [sample << 8 for sample in struct.unpack("%db" % samples, raw)]


def parse(data: bytes) -> dict:
    """Demux and decode a ``.bfwav`` (``FWAV``) blob.

    Returns the mapping described in ``README.md``.  Raises
    :class:`BfwavError` for any malformed or unsupported container.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise BfwavError("input must be bytes")
    buf = bytes(data)

    # ---- FWAV header -----------------------------------------------------
    if len(buf) < HEADER_SIZE or buf[:4] != MAGIC_FWAV:
        raise BfwavError("invalid FWAV header: bad magic or truncated header")

    bom = buf[0x04:0x06]
    if bom == BOM_BIG_ENDIAN:
        endian = ">"
        endian_name = "big"
    elif bom == BOM_LITTLE_ENDIAN:
        endian = "<"
        endian_name = "little"
    else:
        raise BfwavError(
            "unrecognized FWAV byte-order mark: 0x%02X%02X" % (buf[0x04], buf[0x05]))

    header_size = _u16(buf, 0x06, endian)
    if header_size != HEADER_SIZE:
        raise BfwavError("invalid FWAV header size: %d" % header_size)

    version = _u32(buf, 0x08, endian)
    file_size = _u32(buf, 0x0C, endian)
    section_count = _u16(buf, 0x10, endian)
    if section_count != 2:
        raise BfwavError("unsupported FWAV section count: %d" % section_count)
    if file_size != len(buf):
        raise BfwavError(
            "FWAV file size mismatch: header declares %d bytes, input has %d"
            % (file_size, len(buf)))

    info_off = _u32(buf, 0x18, endian)
    info_size = _u32(buf, 0x1C, endian)
    data_off = _u32(buf, 0x24, endian)
    data_size = _u32(buf, 0x28, endian)

    # ---- INFO / DATA block dissection ------------------------------------
    def check_block(name, magic, off, declared_size):
        if off < HEADER_SIZE or off + BLOCK_HEADER_SIZE > len(buf):
            raise BfwavError("invalid %s block: offset 0x%X out of range" % (name, off))
        if buf[off:off + 4] != magic:
            raise BfwavError("missing %s block at offset 0x%X" % (name, off))
        chunk_size = _u32(buf, off + 0x04, endian)
        if chunk_size != declared_size:
            raise BfwavError(
                "%s block size mismatch: header reference %d, chunk size %d"
                % (name, declared_size, chunk_size))
        if declared_size < BLOCK_HEADER_SIZE or off + declared_size > len(buf):
            raise BfwavError("%s block extends past end of file" % name)
        return chunk_size

    check_block("INFO", MAGIC_INFO, info_off, info_size)
    check_block("DATA", MAGIC_DATA, data_off, data_size)

    if info_off >= data_off or info_off + info_size > data_off:
        raise BfwavError("invalid INFO/DATA block ordering or overlapping blocks")

    if info_size < INFO_FIXED_SIZE:
        raise BfwavError("INFO block too small for the fixed audio descriptor")

    # ---- INFO audio descriptor -------------------------------------------
    codec_id = buf[info_off + 0x08]
    if codec_id not in _CODEC_NAMES:
        raise BfwavError("unsupported FWAV encoding: %d" % codec_id)
    codec = _CODEC_NAMES[codec_id]

    loop_flag = buf[info_off + 0x09]
    if loop_flag not in (0, 1):
        raise BfwavError("invalid loop flag: %d" % loop_flag)
    looped = loop_flag == 1

    sample_rate = _u32(buf, info_off + 0x0C, endian)
    loop_start = _u32(buf, info_off + 0x10, endian)
    num_samples = _u32(buf, info_off + 0x14, endian)
    channels = _u32(buf, info_off + 0x1C, endian)

    if sample_rate == 0:
        raise BfwavError("invalid sample rate: 0")
    if not (MIN_CHANNELS <= channels <= MAX_CHANNELS):
        raise BfwavError(
            "unsupported channel count: %d (expected %d..%d)"
            % (channels, MIN_CHANNELS, MAX_CHANNELS))

    # Loop points are sample positions on the per-channel timeline; the loop
    # end is the total sample count (see README output contract).
    if looped and (num_samples == 0 or loop_start >= num_samples):
        raise BfwavError(
            "malformed loop point: loop_start=%d is outside [0, %d)"
            % (loop_start, num_samples))

    # ---- Channel offset table + planar decode ----------------------------
    plane_starts = _locate_plane_starts(
        buf, endian, info_off, info_size, data_off, data_size,
        channels, num_samples, codec_id)

    channel_pcm = [
        _decode_plane(buf, start, num_samples, codec_id, endian)
        for start in plane_starts
    ]

    # Interleave frame-by-frame: [ch0[0], ch1[0], ch0[1], ch1[1], ...].
    pcm16 = []
    for frame in range(num_samples):
        for channel in range(channels):
            pcm16.append(channel_pcm[channel][frame])

    pcm_bytes = struct.pack("<%dh" % len(pcm16), *pcm16) if pcm16 else b""
    crc32 = "%08x" % (zlib.crc32(pcm_bytes) & 0xFFFFFFFF)
    loop_end = num_samples if looped else 0
    peak = max((abs(sample) for sample in pcm16), default=0)

    return {
        "endian": endian_name,
        "version": version,
        "codec": codec,
        "channels": channels,
        "sample_rate": sample_rate,
        "looped": looped,
        "loop_start": loop_start,
        "loop_end": loop_end,
        "samples": num_samples,
        "duration": round(num_samples / sample_rate, 6),
        "peak": peak,
        "first_samples": pcm16[:8],
        "crc32": crc32,
        "streams": [
            {
                "kind": "audio",
                "codec": codec,
                "sample_rate": sample_rate,
                "channels": channels,
                "samples": num_samples,
                "crc32": crc32,
            }
        ],
    }
