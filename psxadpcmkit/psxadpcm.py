"""Sony PlayStation SPU ADPCM (ADPCM_PSX) 16-byte block audio decoder.

Implements the PlayStation SPU ADPCM block format as documented by PSX-SPX:

* 16-byte blocks: 1 header byte (shift/filter), 1 flag byte and 14 data
  bytes holding 28 signed 4-bit samples, low nibble first.
* Five fixed-point prediction filters with coefficients scaled by 1/64.
* The prediction is added with +32 rounding and the result saturated to
  the signed 16-bit range.
* Reserved shift values (13..15) fall back to shift 12.
* Flag byte bit 0 (loop end / end of sample): decoding of the channel
  stops after this block; any remaining payload decodes as silence.
* Flag byte bit 2 (loop start): marks the loop restart point.  Hardware
  would jump back to it on loop end; this one-shot decoder plays the
  sample once and stops at the end flag.
"""
import struct
import zlib


class PsxAdpcmError(ValueError):
    pass


BLOCK_SIZE = 16
SAMPLES_PER_BLOCK = 28
MAX_CHANNELS = 8

# Flag byte bits (PSX-SPX).
FLAG_LOOP_END = 0x01    # end of sample / loop end (voice mutes unless looping)
FLAG_LOOP_START = 0x04  # mark this block as the loop restart point

# Fixed-point prediction filter coefficients (f0, f1), scaled by 1/64.
FILTERS = (
    (0, 0),
    (60, 0),
    (115, -52),
    (98, -55),
    (122, -60),
)

_HEADER = struct.Struct("<8sIHHII")
_MAGIC = b"PSXADPCM"


def _clamp16(v: int) -> int:
    return -32768 if v < -32768 else (32767 if v > 32767 else v)


def _decode_channel(ch_bytes: bytes) -> tuple:
    """Decode one channel of concatenated 16-byte SPU ADPCM blocks.

    Returns (samples, blocks_decoded).  Decoding stops after a block whose
    flag byte has the loop-end/end bit set; trailing blocks are silence.
    """
    if len(ch_bytes) % BLOCK_SIZE:
        raise PsxAdpcmError("channel payload is not block aligned")
    out = []
    s1 = 0
    s2 = 0
    blocks = 0
    loop_start = None
    for off in range(0, len(ch_bytes), BLOCK_SIZE):
        blk = ch_bytes[off : off + BLOCK_SIZE]
        hdr = blk[0]
        flag = blk[1]
        shift = hdr & 0x0F
        if shift > 12:
            shift = 12  # reserved shift values fall back to 12
        filt = hdr >> 4
        if filt >= len(FILTERS):
            raise PsxAdpcmError(f"invalid ADPCM filter index {filt}")
        f0, f1 = FILTERS[filt]
        if flag & FLAG_LOOP_START:
            loop_start = blocks  # loop restart point (one-shot decode: noted only)
        blocks += 1
        for b in blk[2:BLOCK_SIZE]:
            for nib in (b & 0x0F, b >> 4):  # low nibble first
                if nib >= 8:
                    nib -= 16
                delta = (nib << 12) >> shift
                pred = (s1 * f0 + s2 * f1 + 32) >> 6
                sample = _clamp16(delta + pred)
                out.append(sample)
                s2, s1 = s1, sample
        if flag & FLAG_LOOP_END:
            # End of sample: the voice goes silent here.  If a loop start
            # was marked, hardware would repeat from loop_start; a linear
            # decode stops instead of looping forever.
            break
    return out, blocks


def _validate_header(sample_rate, channels, reserved, interleave, data_size, total):
    if sample_rate <= 0:
        raise PsxAdpcmError("invalid sample rate")
    if not 1 <= channels <= MAX_CHANNELS:
        raise PsxAdpcmError("invalid channel count")
    if reserved != 0:
        raise PsxAdpcmError("reserved header field must be zero")
    if interleave % BLOCK_SIZE != 0:
        raise PsxAdpcmError("interleave must be a multiple of 16")
    if channels >= 2 and interleave == 0:
        raise PsxAdpcmError("multi-channel streams require a positive interleave")
    if 24 + data_size > total:
        raise PsxAdpcmError("truncated PSXADPCM payload")
    if channels == 1:
        if data_size % BLOCK_SIZE != 0:
            raise PsxAdpcmError("invalid PSXADPCM payload size")
    elif data_size % (channels * interleave) != 0:
        raise PsxAdpcmError("invalid PSXADPCM payload size")


def _split_channels(payload: bytes, channels: int, interleave: int) -> list:
    """Deinterleave the payload into per-channel byte strings."""
    if channels == 1:
        return [payload]
    stride = channels * interleave
    chans = [bytearray() for _ in range(channels)]
    for off in range(0, len(payload), stride):
        for ch in range(channels):
            start = off + ch * interleave
            chans[ch].extend(payload[start : start + interleave])
    return [bytes(c) for c in chans]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise PsxAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 24:
        raise PsxAdpcmError("invalid PSXADPCM header")
    magic, sample_rate, channels, reserved, interleave, data_size = _HEADER.unpack_from(buf, 0)
    if magic != _MAGIC:
        raise PsxAdpcmError("invalid PSXADPCM header")
    _validate_header(sample_rate, channels, reserved, interleave, data_size, len(buf))

    payload = buf[24 : 24 + data_size]  # trailing bytes are ignored
    decoded = [_decode_channel(raw) for raw in _split_channels(payload, channels, interleave)]

    blocks_per_ch = max((blk for _, blk in decoded), default=0)
    samples_per_ch = max((len(pcm) for pcm, _ in decoded), default=0)

    # Interleave frame-by-frame; shorter channels are zero-padded (silence).
    interleaved = []
    for i in range(samples_per_ch):
        for pcm, _ in decoded:
            interleaved.append(pcm[i] if i < len(pcm) else 0)

    pcm = struct.pack(f"<{len(interleaved)}h", *interleaved) if interleaved else b""
    peak = max((abs(s) for s in interleaved), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "interleave": interleave,
        "blocks_per_channel": blocks_per_ch,
        "samples": samples_per_ch,
        "duration": round(samples_per_ch / sample_rate, 6),
        "peak": peak,
        "first_samples": interleaved[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
