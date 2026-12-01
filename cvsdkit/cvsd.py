"""Bluetooth SCO CVSD container parser and audio decoder.

Implements the CVSD codec parameters of Bluetooth Core Specification
Vol 2, Part B, Section 9.2:

* run-length detector of J = 4 bits (4 consecutive equal bits expand the
  step size, otherwise it decays by 1/64);
* step size clamped to [10, 640] on both expansion and decay;
* leaky integrator with leak factor h = 7/8 (``x = y - y/8``);
* Q10 fractional integer arithmetic with arithmetic (sign-preserving)
  right shifts, emitting signed 16-bit PCM.
"""
import struct
import zlib

FRAC_BITS = 10
# Section 9.2 parameter table: min/max step size, decay 1 - 1/64, leak 7/8.
DELTA_MIN = 10 << FRAC_BITS
DELTA_LIMIT = 640 << FRAC_BITS
Y_MIN = -32768 << FRAC_BITS
Y_MAX = 32767 << FRAC_BITS
# Run-length detector length J = 4 (4-bit shift register).
RUN_BITS = 4
RUN_MASK = (1 << RUN_BITS) - 1
RUN_ALL_ONES = RUN_MASK


class CvsdError(ValueError):
    pass


class _ChannelState:
    """Per-channel CVSD state, kept continuous across packets."""

    __slots__ = ("x_hat", "delta", "shift_reg", "bits_seen")

    def __init__(self) -> None:
        self.x_hat = 0
        self.delta = DELTA_MIN
        self.shift_reg = 0
        self.bits_seen = 0

    def step_bit(self, bit: int) -> int:
        # 4-bit run-length detector (spec J = 4).
        self.shift_reg = ((self.shift_reg << 1) | bit) & RUN_MASK
        self.bits_seen += 1

        if self.bits_seen >= RUN_BITS and (
            self.shift_reg == 0x00 or self.shift_reg == RUN_ALL_ONES
        ):
            # Four consecutive equal bits: expand, clamped at 640.
            nxt = self.delta << 1
            self.delta = DELTA_LIMIT if nxt > DELTA_LIMIT else nxt
        else:
            # Decay by factor 63/64, clamped at the 10 minimum.
            nxt = self.delta - (self.delta >> 6)
            self.delta = DELTA_MIN if nxt < DELTA_MIN else nxt

        y = self.x_hat + (self.delta if bit == 0 else -self.delta)
        # Integrator saturation keeps every output inside signed 16-bit range.
        if y < Y_MIN:
            y = Y_MIN
        elif y > Y_MAX:
            y = Y_MAX

        sample = y >> FRAC_BITS
        # First-order leaky integrator: x_hat = y - y/8 (h = 7/8). Python's
        # right shift is arithmetic, so negative y leaks towards zero too.
        self.x_hat = y - (y >> 3)
        return sample


def _decode_byte(st: _ChannelState, byte_val: int, msb_first: bool) -> list[int]:
    """Decode one CVSD byte into 8 PCM samples honoring the bit order flag."""
    shifts = range(7, -1, -1) if msb_first else range(8)
    return [st.step_bit((byte_val >> shift) & 1) for shift in shifts]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CvsdError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"CVSD0000":
        raise CvsdError("invalid CVSD0000 header")

    sample_rate, channels, flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise CvsdError("invalid sample rate")
    if channels not in (1, 2):
        raise CvsdError("invalid channel count")
    if flags & 0xFE:
        raise CvsdError("non-zero reserved flag bits")

    msb_first = bool(flags & 0x01)
    samples: list[int] = []
    pos = 16

    # One independent state per channel, created once so each channel's
    # decoder persists continuously across every packet (empty ones included).
    states = [_ChannelState() for _ in range(channels)]

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise CvsdError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise CvsdError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        if channels == 1:
            st = states[0]
            for b in pkt:
                samples.extend(_decode_byte(st, b, msb_first))
        else:
            # Stereo packets alternate ch0/ch1 bytes and must be even-sized.
            if pkt_size & 1:
                raise CvsdError("odd-sized stereo packet")
            left_st, right_st = states
            for i in range(0, pkt_size, 2):
                left = _decode_byte(left_st, pkt[i], msb_first)
                right = _decode_byte(right_st, pkt[i + 1], msb_first)
                for ls, rs in zip(left, right):
                    samples.append(ls)
                    samples.append(rs)

    # No trailing bytes are permitted after the last declared packet.
    if pos != len(buf):
        raise CvsdError("trailing bytes after last packet")

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "bit_order": "msb" if msb_first else "lsb",
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
