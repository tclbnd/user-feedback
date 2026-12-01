"""Bluetooth SCO CVSD container parser and audio decoder."""
import struct
import zlib

FRAC_BITS = 10
DELTA_MIN = 10 << FRAC_BITS
DELTA_LIMIT = 640 << FRAC_BITS
Y_MIN = -32768 << FRAC_BITS
Y_MAX = 32767 << FRAC_BITS


class CvsdError(ValueError):
    pass


class _ChannelState:
    __slots__ = ("x_hat", "delta", "shift_reg", "bits_seen")

    def __init__(self) -> None:
        self.x_hat = 0
        self.delta = DELTA_MIN
        self.shift_reg = 0
        self.bits_seen = 0

    def step_bit(self, bit: int) -> int:
        self.shift_reg = ((self.shift_reg << 1) | bit) & 0x07
        self.bits_seen += 1

        if self.bits_seen >= 3 and (self.shift_reg == 0x00 or self.shift_reg == 0x07):
            nxt = self.delta << 1
            self.delta = DELTA_LIMIT if nxt > DELTA_LIMIT else nxt
        else:
            self.delta = self.delta - (self.delta >> 6)

        y = self.x_hat + (self.delta if bit == 0 else -self.delta)
        if y < Y_MIN:
            y = Y_MIN
        elif y > Y_MAX:
            y = Y_MAX

        sample = y >> FRAC_BITS
        self.x_hat = y - (y >> 3)
        return sample


def _decode_byte(st: _ChannelState, byte_val: int) -> list[int]:
    return [st.step_bit((byte_val >> shift) & 1) for shift in range(8)]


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

    msb_first = bool(flags & 0x01)
    samples: list[int] = []
    pos = 16

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise CvsdError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise CvsdError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        st = _ChannelState()
        if channels == 1:
            for b in pkt:
                samples.extend(_decode_byte(st, b))
        else:
            for i in range(0, pkt_size - (pkt_size & 1), 2):
                left = _decode_byte(st, pkt[i])
                right = _decode_byte(st, pkt[i + 1])
                for ls, rs in zip(left, right):
                    samples.append(ls)
                    samples.append(rs)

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
