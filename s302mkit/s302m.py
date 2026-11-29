"""SMPTE 302M AES3 broadcast audio packet unpacker.

Framing follows SMPTE 302M together with the AES3 (IEC 60958) subframe layout
implemented by FFmpeg's ``s302m`` decoder:

* every packet starts with a 4-byte header ``00 | payload_len | channels<<6 |
  depth<<4``.  The channel code is 2 bits (``0..3`` -> 2/4/6/8 channels) and the
  depth code is 2 bits (``0..3`` -> 16/20/24/28 bit, 28 bit being reserved);
* the payload is a raw AES3 bit stream - bit 7 of every byte is transmitted
  first;
* one subframe carries ``bits`` audio bits, transmitted LSB first as required
  by AES3, followed by the four V/U/C/P status bits, which are discarded here;
* SMPTE 337M non-PCM bursts (``Pa = 0xF872``, ``Pb = 0x4E1F``) are detected in a
  payload and handled according to the container's ``non_pcm_mode``.

16-bit samples are emitted as ``s16le``.  20-bit and 24-bit samples are shifted
left so that they are MSB-aligned in signed 32-bit words (``s32le``), giving
every depth the same numeric scale.
"""
import struct
import zlib

MAGIC = b"S302"
SAMPLE_RATE = 48000
CONTAINER_HEADER_BYTES = 8
PACKET_HEADER_BYTES = 4

# Byte-wide bit reversal table (bit 0 <-> bit 7, and so on).
_BIT_REVERSE = bytes(int(format(value, "08b")[::-1], 2) for value in range(256))

# ``non_pcm_mode`` values.  Bit 1 ("decode") selects whether the SMPTE 337M
# burst header is parsed and stripped; bit 0 ("drop") selects whether the
# non-PCM payload is discarded instead of copied to the output byte stream.
NON_PCM_COPY = 0
NON_PCM_DROP = 1
NON_PCM_DECODE_COPY = 2
NON_PCM_DECODE_DROP = 3
NON_PCM_MODES = (NON_PCM_COPY, NON_PCM_DROP, NON_PCM_DECODE_COPY, NON_PCM_DECODE_DROP)
NON_PCM_DROP_BIT = 1
NON_PCM_DECODE_BIT = 2

NON_PCM_HEADER_BYTES = 8  # Pa, Pb, Pc, Pd
NON_PCM_PA = 0xF872
NON_PCM_PB = 0x4E1F


def _preamble_spellings():
    """Yield ``(prefix, endian, bit_reversed)`` for every legal 337M spelling.

    A burst preamble may be stored with either word byte order, and - because
    AES3 transmits each word LSB first - it can also appear bit-reversed in the
    raw payload.  All four spellings are accepted.
    """
    for endian in (">", "<"):
        plain = struct.pack(endian + "HH", NON_PCM_PA, NON_PCM_PB)
        yield plain, endian, False
        yield bytes(_BIT_REVERSE[b] for b in plain), endian, True


NON_PCM_PREAMBLES = tuple(_preamble_spellings())

LAYOUTS = {2: "stereo", 4: "quad", 6: "5.1", 8: "5.1+downmix"}
SAMPLE_FMTS = {16: "s16le", 20: "s32le", 24: "s32le"}

_PACK_S16 = struct.Struct("<h").pack
_PACK_S32 = struct.Struct("<i").pack


class S302mError(ValueError):
    """Raised for malformed or unsupported SMPTE 302M data."""


def reverse_bits(value, width):
    """Reverse the low ``width`` bits of ``value``."""
    if width <= 0:
        return 0
    nbytes = (width + 7) // 8
    result = 0
    for _ in range(nbytes):
        result = (result << 8) | _BIT_REVERSE[value & 0xFF]
        value >>= 8
    return result >> (nbytes * 8 - width)


def _parse_packet_header(pkt, index):
    """Validate a 4-byte SMPTE 302M header, returning ``(channels, bits)``."""
    if len(pkt) < PACKET_HEADER_BYTES:
        raise S302mError("truncated SMPTE 302M header in packet %d" % index)
    if pkt[0] != 0x00:
        raise S302mError("reserved byte set in SMPTE 302M header of packet %d" % index)
    payload_len = len(pkt) - PACKET_HEADER_BYTES
    if pkt[1] != payload_len:
        raise S302mError(
            "SMPTE 302M payload length mismatch in packet %d: header says %d, got %d"
            % (index, pkt[1], payload_len)
        )
    if pkt[2] & 0x3F or pkt[3] & 0xCF:
        raise S302mError("reserved SMPTE 302M header bits set in packet %d" % index)
    channels = ((pkt[2] >> 6) & 0x03) * 2 + 2
    bits = ((pkt[3] >> 4) & 0x03) * 4 + 16
    return channels, bits


def _check_depth(bits, index):
    """Reject the reserved 28-bit code and any other unsupported depth."""
    if bits not in SAMPLE_FMTS:
        raise S302mError("unsupported SMPTE 302M sample depth %d in packet %d" % (bits, index))


def _decode_payload(payload, channels, bits):
    """Decode an AES3 payload into (frames, interleaved LE PCM, peak)."""
    frame_bits = channels * (bits + 4)
    total_bits = len(payload) * 8
    if total_bits % frame_bits:
        raise S302mError(
            "SMPTE 302M payload of %d bits is not a whole number of %d-bit frames"
            % (total_bits, frame_bits)
        )

    frames = total_bits // frame_bits

    # Convert the whole payload to one big integer and slice fixed-width fields
    # out of it: far cheaper in Python than a bit-at-a-time reader.  The first
    # subframe's audio word sits in the most significant bits of the stream and
    # the four status bits that follow it are simply skipped by the stride.
    stream = int.from_bytes(payload, "big")
    steps = range(total_bits - bits, -1, -(bits + 4))
    values = [(stream >> offset) & ((1 << bits) - 1) for offset in steps]

    if bits == 16:
        sign_bit, bias, shift, pack = 0x8000, 0x10000, 0, _PACK_S16
    else:
        sign_bit = 1 << (bits - 1)
        bias = 1 << bits
        shift = 32 - bits
        pack = _PACK_S32

    pcm = bytearray()
    peak = 0
    for value in values:
        # AES3 transmits each word LSB first, so undo the bit order first.
        sample = reverse_bits(value, bits)
        sample = sample - bias if sample & sign_bit else sample
        if shift:
            sample <<= shift  # MSB-align 20/24-bit samples in a 32-bit word
        pcm += pack(sample)
        magnitude = -sample if sample < 0 else sample
        if magnitude > peak:
            peak = magnitude
    return frames, pcm, peak


def _detect_non_pcm(payload):
    """Return ``(endian, reverse)`` if ``payload`` starts with a 337M preamble."""
    for preamble, endian, reverse in NON_PCM_PREAMBLES:
        if payload.startswith(preamble):
            return endian, reverse
    return None


def _parse_non_pcm_header(payload, endian, reverse, index):
    """Validate a SMPTE 337M burst header, returning ``(data_type, burst)``."""
    if len(payload) < NON_PCM_HEADER_BYTES:
        raise S302mError("truncated SMPTE 337M non-PCM header in packet %d" % index)
    header = payload[:NON_PCM_HEADER_BYTES]
    if reverse:
        header = bytes(_BIT_REVERSE[b] for b in header)
    pa, pb, pc, pd = struct.unpack(endian + "HHHH", header)
    if (pa, pb) != (NON_PCM_PA, NON_PCM_PB):
        raise S302mError("invalid SMPTE 337M non-PCM preamble in packet %d" % index)
    available = len(payload) - NON_PCM_HEADER_BYTES
    if pd > available:
        raise S302mError(
            "SMPTE 337M burst length %d exceeds %d available bytes in packet %d"
            % (pd, available, index)
        )
    data_type = (pc >> 8) & 0x1F
    burst = payload[NON_PCM_HEADER_BYTES:NON_PCM_HEADER_BYTES + pd]
    if reverse:
        burst = bytes(_BIT_REVERSE[b] for b in burst)
    return data_type, burst


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise S302mError("input must be bytes")
    buf = bytes(data)
    if len(buf) < CONTAINER_HEADER_BYTES:
        raise S302mError("truncated S302 container header")
    if buf[:4] != MAGIC:
        raise S302mError("missing S302 container header")
    non_pcm_mode, reserved, num_packets = struct.unpack_from("<BBH", buf, 4)
    if non_pcm_mode not in NON_PCM_MODES:
        raise S302mError("invalid non_pcm_mode: %d" % non_pcm_mode)
    if reserved != 0:
        raise S302mError("reserved S302 header byte must be zero")

    pos = CONTAINER_HEADER_BYTES
    out_bytes = bytearray()
    channels = 0
    bits = 0
    samples = 0
    packets = 0
    peak = 0
    non_pcm_types = []

    for index in range(num_packets):
        if pos + 4 > len(buf):
            raise S302mError("truncated packet length for packet %d" % index)
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len < 4:
            raise S302mError("packet %d is shorter than its 4-byte header" % index)
        if pos + pkt_len > len(buf):
            raise S302mError("truncated packet %d" % index)
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        pkt_channels, pkt_bits = _parse_packet_header(pkt, index)
        payload = pkt[PACKET_HEADER_BYTES:]

        non_pcm = _detect_non_pcm(payload)
        if non_pcm is not None:
            data_type, burst = _parse_non_pcm_header(payload, non_pcm[0], non_pcm[1], index)
            non_pcm_types.append(data_type)
            if not non_pcm_mode & NON_PCM_DROP_BIT:
                out_bytes += burst if non_pcm_mode & NON_PCM_DECODE_BIT else payload
                packets += 1
            continue

        _check_depth(pkt_bits, index)
        if channels == 0:
            channels, bits = pkt_channels, pkt_bits
        elif (pkt_channels, pkt_bits) != (channels, bits):
            raise S302mError(
                "mismatched frame size in packet %d: %d channels / %d bits, expected %d / %d"
                % (index, pkt_channels, pkt_bits, channels, bits)
            )

        frames, pcm, pkt_peak = _decode_payload(payload, channels, bits)
        out_bytes += pcm
        samples += frames
        packets += 1
        if pkt_peak > peak:
            peak = pkt_peak

    if pos != len(buf):
        raise S302mError("trailing bytes after packet %d" % num_packets)

    return {
        "sample_rate": SAMPLE_RATE,
        "channels": channels,
        "layout": LAYOUTS.get(channels, ""),
        "bits": bits,
        "sample_fmt": SAMPLE_FMTS.get(bits, ""),
        "packets": packets,
        "samples": samples,
        "non_pcm_types": non_pcm_types,
        "peak": peak,
        "crc32": "%08x" % (zlib.crc32(out_bytes) & 0xFFFFFFFF),
    }
