"""Creative Sound Blaster Pro 2/3/4-bit ADPCM container parser and decoder.

The compressed payload follows the FFmpeg ``ADPCM_SBPRO_2`` /
``ADPCM_SBPRO_3`` (2.6-bit) / ``ADPCM_SBPRO_4`` codecs:

* ``adpcm_sbpro_expand`` math with a 2-bit magnitude shift of ``7 + step``,
  predictor clamped to ``[-16384, 16256]`` and adaptive step in ``0..3``.
* 4-bit bytes unpack high nibble then low nibble.
* 2-bit bytes unpack four codewords LSB-first.
* 2.6-bit bytes alternate between ``2+3+3`` and ``3+3+2`` layouts
  (FFmpeg ``sbpro_3_state``); the layout phase persists across packets.
"""
import struct
import zlib


MAGIC = b"SBPRO000"
HEADER_SIZE = 16
PREDICTOR_MAX = 16256
PREDICTOR_MIN = -16384
STEP_MAX = 3


class SbProError(ValueError):
    pass


class _ChannelState:
    """Per-channel ADPCM state (FFmpeg ADPCMChannelStatus subset)."""

    __slots__ = ("predictor", "step")

    def __init__(self):
        self.predictor = 0
        self.step = 0


def _expand(ch: "_ChannelState", nibble: int, size: int) -> int:
    """Expand one SBPRO ADPCM codeword, matching adpcm_sbpro_expand()."""
    sign = nibble & (1 << (size - 1))
    delta = nibble & ((1 << (size - 1)) - 1)
    diff = delta << (7 + ch.step)
    if sign:
        ch.predictor -= diff
    else:
        ch.predictor += diff

    if ch.predictor > PREDICTOR_MAX:
        ch.predictor = PREDICTOR_MAX
    elif ch.predictor < PREDICTOR_MIN:
        ch.predictor = PREDICTOR_MIN

    if delta >= 6 and ch.step < STEP_MAX:
        ch.step += 1
    elif delta == 0 and ch.step > 0:
        ch.step -= 1

    return ch.predictor


class _SbProDecoder:
    """Stateful SBPRO decoder; state lives for the whole stream."""

    def __init__(self, channels: int, bits: int):
        self.channels = channels
        self.bits = bits
        self.states = [_ChannelState() for _ in range(channels)]
        # FFmpeg sbpro_3_state: alternating byte layout of 2.6-bit packing.
        self.phase3 = 0

    def set_reference(self, channel: int, raw: int) -> int:
        predictor = 128 * (raw - 0x80)
        self.states[channel].predictor = predictor
        return predictor

    def _codewords(self, payload: bytes):
        """Yield (nibble, size) codewords in decode order."""
        if self.bits == 4:
            for byte in payload:
                yield (byte >> 4) & 0x0F, 4
                yield byte & 0x0F, 4
        elif self.bits == 3:
            for byte in payload:
                if self.phase3 == 0:
                    # Layout A: 2-bit, 3-bit, 3-bit (LSB first).
                    yield byte & 0x03, 2
                    yield (byte >> 2) & 0x07, 3
                    yield (byte >> 5) & 0x07, 3
                    self.phase3 = 1
                else:
                    # Layout B: 3-bit, 3-bit, 2-bit (LSB first).
                    yield byte & 0x07, 3
                    yield (byte >> 3) & 0x07, 3
                    yield (byte >> 6) & 0x03, 2
                    self.phase3 = 0
        else:  # bits == 2: four 2-bit codewords, LSB-first.
            for byte in payload:
                yield byte & 0x03, 2
                yield (byte >> 2) & 0x03, 2
                yield (byte >> 4) & 0x03, 2
                yield (byte >> 6) & 0x03, 2

    def decode_payload(self, payload: bytes) -> list:
        pcm = []
        for index, (nibble, size) in enumerate(self._codewords(payload)):
            # Stereo codewords alternate left/right; each channel keeps
            # its own predictor and step so no state can leak across.
            channel = self.states[index % self.channels]
            pcm.append(_expand(channel, nibble, size))
        return pcm


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SbProError("input must be bytes-like")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[:8] != MAGIC:
        raise SbProError("invalid SBPRO000 header")

    sample_rate, channels, bits, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise SbProError("sample rate must be greater than zero")
    if channels not in (1, 2):
        raise SbProError("channels must be 1 (mono) or 2 (stereo)")
    if bits not in (2, 3, 4):
        raise SbProError("bit width must be 2, 3 or 4")
    if bits == 3 and channels != 1:
        raise SbProError("3-bit (2.6-bit) mode supports mono only")

    decoder = _SbProDecoder(channels, bits)
    samples: list[int] = []
    pos = HEADER_SIZE
    reference_done = False

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise SbProError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_size > len(buf) - pos:
            raise SbProError("truncated packet payload")
        payload = buf[pos : pos + pkt_size]
        pos += pkt_size

        if pkt_size == 0:
            # Empty packets carry neither references nor compressed data.
            continue

        if not reference_done:
            # The first non-empty packet holds one raw unsigned reference
            # sample per channel (left then right for stereo).
            if pkt_size < channels:
                raise SbProError(
                    "insufficient bytes for channel reference sample(s)"
                )
            for channel in range(channels):
                samples.append(decoder.set_reference(channel, payload[channel]))
            payload = payload[channels:]
            reference_done = True

        # All other bytes (and all later packets) continue the same state.
        samples.extend(decoder.decode_payload(payload))

    if pos != len(buf):
        raise SbProError("trailing bytes after last packet")

    pcm = struct.pack("<%dh" % len(samples), *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "bits": bits,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": "%08x" % (zlib.crc32(pcm) & 0xFFFFFFFF),
    }
