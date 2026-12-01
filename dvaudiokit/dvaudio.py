"""IEC 61834 DV Audio (DVAUDIO) container parser and stereo decoder.

Implements the ``DVAUDPK0`` compact container and DV audio DIF-block
decoding conforming to FFmpeg ``libavcodec/dvaudiodec.c``,
``libavcodec/dvaudio.h`` and ``libavformat/dv.c``:

* AAUX source pack (AS) extraction of the dynamic per-frame sample count
  and sample rate (``dv_get_audio_sample_count``),
* audio sample-pair unshuffling per the DV audio shuffle matrix,
* 16-bit linear big-endian stereo with ``0x8000`` error-code muting,
* 12-bit nonlinear companded stereo (three-byte packing) with ``0x800``
  error-code muting and ``dv_audio_12to16`` expansion.
"""
import struct
import zlib

MAGIC = b"DVAUDPK0"
HEADER_SIZE = 16

BLOCK_SIZE_NTSC = 7200  # 525/60
BLOCK_SIZE_PAL = 8640  # 625/50

FREQ_TABLE = (48000, 44100, 32000)

# dv_audio_min_samples from libavformat/dv.c, indexed [freq_code][dsf]
# where dsf == 0 for 625/50 (PAL) and 1 for 525/60 (NTSC).
MIN_SAMPLES = (
    (1896, 1580),  # 48000 Hz: (PAL, NTSC)
    (1742, 1452),  # 44100 Hz
    (1264, 1053),  # 32000 Hz
)

# Byte offset of the AAUX source (AS) pack payload inside a DV frame.
AAUX_SRC_OFFSET = 244

# DV audio error codes (muted to silence).
ERROR_CODE_16BIT = 0x8000
ERROR_CODE_12BIT = 0x800


class DvAudioError(ValueError):
    """Malformed DVAUDPK0 container or DV audio frame."""


def dv_audio_12to16(code: int) -> int:
    """Expand a 12-bit nonlinear (companded) DV audio code to signed 16-bit PCM.

    Mirrors ``dv_audio_12to16`` from FFmpeg ``libavcodec/dvaudio.h``: the
    12-bit code is a two's-complement value whose magnitude is laid out as
    a 3-bit segment plus an 8-bit mantissa.  Segments 0 and 1 are linear;
    higher segments left-shift the mantissa plus its hidden bit, adding the
    rounding half-step at the bottom.
    """
    if code & 0x800:
        return -_expand_12bit((0x1000 - code) & 0xFFF)
    return _expand_12bit(code)


def _expand_12bit(magnitude: int) -> int:
    segment = (magnitude >> 8) & 0x07
    if segment < 2:
        return magnitude
    return (((magnitude & 0xFF) + 256) << (segment - 1)) | (1 << (segment - 2))


def _unshuffle_offset(i: int, a: int, b: int, is_12bit: bool) -> int:
    """Byte offset of sample pair *i* inside a DV audio DIF block sequence.

    ``a`` is 18 (PAL) or 15 (NTSC), ``b == 3 * a``; see the audio shuffle
    matrix in libavcodec/dvaudiodec.c.
    """
    return (
        80 * ((21 * (i % 3) + 9 * (i // 3) + ((i // a) % 3)) % b)
        + (2 + is_12bit) * (i // b)
        + 8
    )


def _decode_frame(src: bytes, nb: int, is_pal: bool, is_12bit: bool, out: list) -> None:
    a = 18 if is_pal else 15
    b = 3 * a
    right_delta = 4320 if is_pal else 3600

    for i in range(nb):
        off = _unshuffle_offset(i, a, b, is_12bit)
        if is_12bit:
            lc = (src[off] << 4) | (src[off + 2] >> 4)
            rc = (src[off + 1] << 4) | (src[off + 2] & 0x0F)
            if lc == ERROR_CODE_12BIT or rc == ERROR_CODE_12BIT:
                lc = rc = 0
            else:
                lc = dv_audio_12to16(lc)
                rc = dv_audio_12to16(rc)
        else:
            lc = struct.unpack_from(">h", src, off)[0]
            rc = struct.unpack_from(">h", src, off + right_delta)[0]
            if lc == -ERROR_CODE_16BIT or rc == -ERROR_CODE_16BIT:
                lc = rc = 0
        out.append(lc)
        out.append(rc)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DvAudioError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise DvAudioError("invalid DVAUDPK0 header")

    block_size, bits_per_sample, flags, frame_count = struct.unpack_from("<HBBI", buf, 8)
    if block_size not in (BLOCK_SIZE_NTSC, BLOCK_SIZE_PAL):
        raise DvAudioError(f"unsupported block size: {block_size}")
    if bits_per_sample not in (12, 16):
        raise DvAudioError(f"unsupported bits per sample: {bits_per_sample}")
    if flags != 0:
        raise DvAudioError(f"unsupported flags: {flags}")

    is_pal = block_size == BLOCK_SIZE_PAL
    is_12bit = bits_per_sample == 12
    a = 18 if is_pal else 15
    b = 3 * a
    # DIF payload capacity in sample pairs per frame.
    capacity = (24 if is_12bit else 36) * b

    pos = HEADER_SIZE
    sample_rate = 0
    frame_samples: list = []
    samples: list = []

    for frame_idx in range(frame_count):
        if pos + 4 > len(buf):
            raise DvAudioError(f"truncated frame length at frame {frame_idx}")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_size != block_size:
            raise DvAudioError(
                f"frame {frame_idx}: packet size {pkt_size} != block size {block_size}"
            )
        if pos + pkt_size > len(buf):
            raise DvAudioError(f"truncated frame payload at frame {frame_idx}")
        src = buf[pos : pos + pkt_size]
        pos += pkt_size

        # AAUX source pack: dynamic sample count, sample rate, quantization.
        af_size = src[AAUX_SRC_OFFSET] & 0x3F
        freq_code = (src[AAUX_SRC_OFFSET + 3] >> 3) & 0x07
        quant_code = src[AAUX_SRC_OFFSET + 3] & 0x07
        if freq_code >= len(FREQ_TABLE):
            raise DvAudioError(
                f"frame {frame_idx}: invalid AAUX sample-rate code {freq_code}"
            )
        expected_quant = 1 if is_12bit else 0
        if quant_code != expected_quant:
            raise DvAudioError(
                f"frame {frame_idx}: AAUX quantization code {quant_code} does not "
                f"match {bits_per_sample}-bit stream"
            )
        rate = FREQ_TABLE[freq_code]
        if sample_rate and rate != sample_rate:
            raise DvAudioError(
                f"frame {frame_idx}: sample rate changed from {sample_rate} to {rate}"
            )
        sample_rate = rate

        nb = af_size + MIN_SAMPLES[freq_code][0 if is_pal else 1]
        if nb > capacity:
            raise DvAudioError(
                f"frame {frame_idx}: sample count {nb} exceeds DIF capacity {capacity}"
            )
        frame_samples.append(nb)

        _decode_frame(src, nb, is_pal, is_12bit, samples)

    if pos != len(buf):
        raise DvAudioError(f"trailing bytes after last frame: {len(buf) - pos}")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // 2
    duration = round(per_ch / sample_rate, 6) if sample_rate > 0 else 0.0
    return {
        "system": "PAL" if is_pal else "NTSC",
        "bits_per_sample": bits_per_sample,
        "channels": 2,
        "sample_rate": sample_rate,
        "frames": frame_count,
        "frame_samples": frame_samples,
        "samples": per_ch,
        "duration": duration,
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
