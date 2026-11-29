"""Nintendo GameCube AFC (.afc) ADPCM audio decoder.

Implements the FFmpeg ``ADPCM_AFC`` sample format inside the 32-byte
big-endian ``.afc`` container:

* ADPCM data is organised in 9-byte frames, each holding 16 four-bit
  samples for one channel.  The first byte of a frame is the header:
  the high nibble selects one of 16 second-order predictor coefficient
  pairs (see ``afckit.tables.AFC_COEFFS``), the low nibble is the scale
  shift (``scale = 1 << shift``).
* Frames are grouped into blocks of ``block_samples`` samples per
  channel; inside a block all frames of channel 0 come first, then all
  frames of channel 1, and so on.
* Predictor history carries over across frames and blocks.
"""
import struct
import zlib

from .tables import AFC_COEFFS

HEADER_SIZE = 32
FRAME_SIZE = 9          # 1 header byte + 8 data bytes
FRAME_DATA_BYTES = 8    # 8 bytes -> 16 nibbles
FRAME_SAMPLES = 16
MAX_CHANNELS = 4


class AfcError(ValueError):
    pass


def _clip16(value):
    if value > 32767:
        return 32767
    if value < -32768:
        return -32768
    return value


def _decode_frame(buf, offset, hist1, hist2, out):
    """Decode one 9-byte AFC frame (16 samples) of a single channel.

    Returns the updated ``(hist1, hist2)`` predictor history.
    """
    header = buf[offset]
    coef_index = header >> 4
    scale = 1 << (header & 0x0F)
    coef1 = AFC_COEFFS[0][coef_index]
    coef2 = AFC_COEFFS[1][coef_index]
    for i in range(FRAME_DATA_BYTES):
        byte = buf[offset + 1 + i]
        for nibble in (byte >> 4, byte & 0x0F):
            if nibble >= 8:
                nibble -= 16
            sample = (((nibble * scale) << 11) + 1024
                      + coef1 * hist1 + coef2 * hist2) >> 11
            sample = _clip16(sample)
            out.append(sample)
            hist2 = hist1
            hist1 = sample
    return hist1, hist2


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AfcError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE:
        raise AfcError("AFC file shorter than 32-byte header")

    (data_size, total_samples, sample_rate, channels_field,
     loop_flag, loop_start, loop_end) = struct.unpack_from(">IIHHIII", buf, 0)
    block_samples = buf[24]

    if sample_rate == 0:
        raise AfcError("sample rate must be non-zero")

    if channels_field == 0:
        channels = 2  # default stereo
    elif 1 <= channels_field <= MAX_CHANNELS:
        channels = channels_field
    else:
        raise AfcError("unsupported channel count: %d" % channels_field)

    if block_samples == 0:
        block_samples = FRAME_SAMPLES
    if block_samples % FRAME_SAMPLES != 0:
        raise AfcError("block_samples must be a multiple of 16")
    frames_per_block = block_samples // FRAME_SAMPLES

    if loop_flag not in (0, 1):
        raise AfcError("invalid loop flag: %d" % loop_flag)

    if data_size == 0:
        raise AfcError("empty ADPCM data")
    if data_size != len(buf) - HEADER_SIZE:
        raise AfcError("data_size does not match file size")
    block_bytes = FRAME_SIZE * frames_per_block * channels
    if data_size % block_bytes != 0:
        raise AfcError("data_size not aligned to whole blocks")

    decoded_per_channel = (data_size // (FRAME_SIZE * channels)) * FRAME_SAMPLES
    if not 1 <= total_samples <= decoded_per_channel:
        raise AfcError("total_samples out of range")

    loop = bool(loop_flag)
    if loop:
        if not (loop_start < loop_end <= total_samples):
            raise AfcError("loop bounds out of range")
    else:
        loop_start = 0

    # Decode every block.  Within a block, each channel's frames are
    # stored contiguously; predictor history persists across blocks.
    pcm = [[] for _ in range(channels)]
    hist1 = [0] * channels
    hist2 = [0] * channels
    offset = HEADER_SIZE
    for _ in range(data_size // block_bytes):
        for ch in range(channels):
            for _ in range(frames_per_block):
                hist1[ch], hist2[ch] = _decode_frame(
                    buf, offset, hist1[ch], hist2[ch], pcm[ch])
                offset += FRAME_SIZE

    # Truncate each channel exactly to total_samples, then interleave.
    interleaved = []
    for frame in zip(*(ch_pcm[:total_samples] for ch_pcm in pcm)):
        interleaved.extend(frame)
    pcm_bytes = struct.pack("<%dh" % len(interleaved), *interleaved)

    return {
        "sample_rate": sample_rate,
        "channels": channels,
        "samples": total_samples,
        "loop": loop,
        "loop_start": loop_start,
        "duration": round(total_samples / sample_rate, 6),
        "peak": max(abs(s) for s in interleaved),
        "crc32": "%08x" % zlib.crc32(pcm_bytes),
        "first_samples": interleaved[:8],
    }
