"""ITU-T G.722 dual-subband speech container parser and decoder.

Implements the receive side of the ITU-T G.722 wideband codec (dual 4 kHz
sub-band ADPCM) following the fixed-point arithmetic of FFmpeg
``libavcodec/g722.c`` / ``g722dec.c`` / ``g722dsp.c``:

* inverse quantization with the 6/5/4-bit low-band table selected by the
  active codeword width (64/56/48 kbps), with low bits masked off;
* pole/zero adaptive predictor (:data:`ap` / :data:`b` taps), logarithmic
  quantizer scale-factor adaptation and the 4-bit core feedback path;
* 24-tap quadrature mirror (QMF) synthesis filter bank producing two 16 kHz
  PCM samples per codeword;
* all predictor, scale-factor and QMF delay-line state is held in a single
  :class:`G722Decoder` instance and therefore persists across packets.
"""
import struct
import zlib

from .tables import (
    HIGH_INV_QUANT,
    HIGH_LOG_FACTOR_STEP,
    LOW_INV_QUANT4,
    LOW_INV_QUANT5,
    LOW_INV_QUANT6,
    LOW_LOG_FACTOR_STEP,
    QMF_COEFFS,
)

MAGIC = b"G722STRM"
HEADER_SIZE = 16
SUPPORTED_RATES = (16000,)
SUPPORTED_WIDTHS = (6, 7, 8)
LOW_INV_QUANT = {
    8: LOW_INV_QUANT6,
    7: LOW_INV_QUANT5,
    6: LOW_INV_QUANT4,
}


class G722Error(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _clip_scale(val: int) -> int:
    """Clamp the logarithmic quantizer scale factor to its 13-bit range."""
    return max(-4096, min(4095, val))


def _update_predictor(band, d: int) -> None:
    """Update the adaptive pole/zero predictor (``update_p`` in g722.c)."""
    ap, b, sg, s = band["ap"], band["b"], band["sg"], band["s"]

    # Zero (transversal) section: 6 quantized-reconstruction taps.
    sg[0] = d
    sg[1] = (1 if d >= 0 else -1) * (1 if s[0] >= 0 else -1)
    b[0] = (128 * abs(d)) >> 15
    b[3] = 64 * ((d * s[2]) >> 15)
    b[1] = (3 * b[3]) >> 1
    b[2] = (b[3] - b[1]) >> 1
    b[4] = b[5] = 0
    s[0] = d
    p = (b[0] * sg[0] + b[1] * sg[1] + b[2] * sg[2]
         + b[3] * sg[3] + b[4] * sg[4] + b[5] * sg[5]) >> 15

    # Pole (recursive) section: 2 adaptation taps plus the unit feedback tap.
    ap[2] = 128
    ap[0] = 192 * ((s[0] * s[1]) >> 15)
    ap[1] = (64 * ((s[0] * s[2]) >> 15)) - ((ap[0] * 3) >> 2)
    band["s_pole"] = (
        (ap[2] * s[0] + ap[1] * s[1] + ap[0] * s[2]) >> 7
    )
    p += band["s_pole"]

    # Shift both delay lines by one sample.
    s[1], s[2] = s[0], s[1]
    sg[2], sg[3], sg[4], sg[5] = sg[1], sg[2], sg[3], sg[4]
    band["s_zero"] = p


def _decode_low(band, code: int, bits_per_cw: int) -> int:
    """Decode one low-sub-band ADPCM codeword (``g722_decode_low``)."""
    if bits_per_cw == 8:
        # 64 kbps: all six low bits carry the 6-bit quantization index.
        ilow = code & 0x3F
    elif bits_per_cw == 7:
        # 56 kbps: five significant bits occupy the top of the byte; mask
        # off the unused LSB and shift into the 32-entry 5-bit table.
        ilow = (code & 0x7E) >> 2
    else:
        # 48 kbps: four significant bits occupy the top of the byte; mask
        # off the two unused LSBs and shift into the 16-entry 4-bit table.
        ilow = (code & 0x78) >> 3
    dlow = (band["scale_factor"] * LOW_INV_QUANT[bits_per_cw][ilow]) >> 12
    dlow = (dlow << 2) >> 2
    rlow = _clip_s16(dlow + band["s_zero"] + band["s_pole"])

    # The 16-entry log-step table is indexed by the 4-bit quantizer core:
    # the upper nibble of the (padded) 6-bit low code.
    step_index = (ilow & 0x3F) >> (6 if bits_per_cw == 8 else
                                   5 if bits_per_cw == 7 else 4)
    band["scale_factor"] = _clip_scale(
        (band["scale_factor"] * LOW_LOG_FACTOR_STEP[step_index]) >> 10
    )

    band["r"] = rlow
    _update_predictor(band, dlow)
    return rlow


def _decode_high(band, ihigh: int) -> int:
    """Decode one high-sub-band ADPCM codeword (``g722_decode_high``)."""
    dhigh = (band["scale_factor"] * HIGH_INV_QUANT[ihigh]) >> 12
    dhigh = (dhigh << 2) >> 2
    rhigh = _clip_s16(dhigh + band["s_zero"] + band["s_pole"])

    band["scale_factor"] = _clip_scale(
        (band["scale_factor"] * HIGH_LOG_FACTOR_STEP[ihigh >> 1]) >> 10
    )

    band["r"] = rhigh
    _update_predictor(band, dhigh)
    return rhigh


def _qmf_synth(xlow: int, xhigh: int, delay: list) -> tuple:
    """24-tap QMF analysis/synthesis filter bank (``g722dsp`` apply_qmf).

    ``delay`` holds the 22-sample history; returns the next two 16 kHz PCM
    samples (even/odd output slots).
    """
    xeven = xhigh - xlow
    xodd = xhigh + xlow

    delay[22] = delay[20] = xeven
    delay[23] = delay[21] = xodd

    even = 0
    odd = 0
    for j in range(12):
        c = QMF_COEFFS[j]
        even += c * (delay[2 * j] + delay[22 - 2 * j])
        odd += c * (delay[2 * j + 1] + delay[23 - 2 * j])

    for k in range(22):
        delay[k] = delay[k + 2]

    return _clip_s16(even >> 15), _clip_s16(odd >> 15)


class G722Decoder:
    """Stateful dual-sub-band G.722 decoder; state persists across packets."""

    def __init__(self) -> None:
        self.band = [
            {
                "s_pole": 0,
                "s_zero": 0,
                "r": 0,
                "scale_factor": 8 if i == 0 else 2,
                "ap": [0, 0, 64],
                "b": [0] * 6,
                "sg": [0] * 6,
                "s": [0] * 3,
            }
            for i in range(2)
        ]
        self.qmf_delay = [0] * 24
        self.out = [0, 0]

    def decode_codeword(self, byte: int, bits_per_cw: int) -> tuple:
        # High-band code always occupies the top two bits; the low band uses
        # the remaining 6/5/4 significant bits depending on the bitrate.
        ihigh = (byte >> (bits_per_cw - 2)) & 3
        rlow = _decode_low(self.band[0], byte, bits_per_cw)
        rhigh = _decode_high(self.band[1], ihigh)

        even, odd = _qmf_synth(rlow, rhigh, self.qmf_delay)
        self.out[0] = even
        self.out[1] = odd
        return even, odd


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise G722Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise G722Error("invalid G722STRM header")

    sample_rate, bits_per_cw, flags, packet_count = struct.unpack_from(
        "<HBBI", buf, 8
    )
    if sample_rate not in SUPPORTED_RATES:
        raise G722Error(f"unsupported sample rate {sample_rate}, expected 16000")
    if bits_per_cw not in SUPPORTED_WIDTHS:
        raise G722Error(
            f"unsupported codeword width {bits_per_cw}, expected 6, 7 or 8"
        )
    if flags != 0:
        raise G722Error(f"non-zero reserved flags: {flags}")

    decoder = G722Decoder()
    samples: list[int] = []
    pos = HEADER_SIZE
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise G722Error("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise G722Error("truncated packet payload")
        # Empty packets are legal: they simply advance no samples while the
        # decoder history is retained.
        for byte in buf[pos : pos + pkt_size]:
            samples.extend(decoder.decode_codeword(byte, bits_per_cw))
        pos += pkt_size

    if pos != len(buf):
        raise G722Error(f"trailing bytes after final packet: {len(buf) - pos}")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "sample_rate": sample_rate,
        "bits_per_codeword": bits_per_cw,
        "bitrate": bits_per_cw * 8000,
        "packets": packet_count,
        "samples": len(samples),
        "duration": round(len(samples) / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
