"""DFPWM1a (.dfpwm): 1-bit adaptive audio stream decoder.

DFPWM1a stores audio as a stream of 1-bit samples.  Bits are packed least
significant bit first, and every bit is fed through a small adaptive state
machine which reconstructs unsigned 8-bit PCM.

Each channel owns one :class:`ChannelDecoder`, holding four state values:

``charge``
    Signed accumulator of the bit stream (``-128..127``).  A bit moves it one
    unit while the charge already has the bit's polarity, and two units when
    the bit has to cross zero first.  The step is therefore never smaller
    than one: even a charge resting exactly on zero is moved by the next
    bit.  That guaranteed advance is the *anti-stall* rule, and it keeps the
    integrator symmetric around the midpoint.

``strength``
    Adaptive response strength (``0..127``), i.e. how loudly the bit stream
    is reconstructed.  A bit that repeats its predecessor raises it by one,
    so a long run of equal bits is reconstructed louder than a short one --
    the adaptation that lets DFPWM follow loud passages quickly and quiet
    ones gently.  A bit that reverses the run keeps only three quarters of
    the strength instead (``strength -= strength/4``).  This is the
    *anti-ringing* rule: fast alternation cannot reinforce itself, the
    strength collapses towards zero and the output settles on the midpoint
    instead of ringing around it.

``filtered``
    State of the first-order low-pass filter applied to ``charge*strength``:
    on every sample it moves one sixteenth of the way to that target, and it
    is itself kept in signed 8-bit range.  The filter removes most of the
    switching noise of the 1-bit stream and is what turns the reconstruction
    into a smooth waveform instead of a square wave.

``prev_bit``
    The previous bit, used by the anti-ringing rule.

The reconstructed sample is ``filtered + 128``, so it always fits unsigned
8-bit PCM.  128 is the midpoint, so an alternating stream (the way DFPWM1a
encodes silence) decodes to a flat midpoint, while a long run of equal bits
drives the output towards the corresponding rail.

All divisions truncate towards zero, matching the C reference
implementation.
"""
import struct
import zlib

MAGIC = b"DFPWM001"

# Charge accumulator constants.
CHARGE_MIN = -128
CHARGE_MAX = 127
CHARGE_STEP = 1          # bit agrees with the sign of the charge
CHARGE_STEP_CROSS = 2    # bit has to cross zero: anti-stall advance

# Response strength constants.
STRENGTH_MIN = 0
STRENGTH_MAX = 127
STRENGTH_STEP = 1        # growth per bit that continues the run
STRENGTH_DECAY = 4       # a reversing bit keeps 3/4 of the strength

# First-order low-pass filter of charge*strength, and the u8 PCM midpoint.
FILTER_MIN = -128
FILTER_MAX = 127
FILTER_DIV = 16          # low-pass: 1/16 of the difference per sample
PCM_MIDPOINT = 128

BITS_PER_BYTE = 8


class DfpwmError(ValueError):
    pass


def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _trunc_div(value, divisor):
    """Integer division truncated towards zero (C semantics)."""
    if value >= 0:
        return value // divisor
    return -((-value) // divisor)


class ChannelDecoder:
    """DFPWM1a state machine for a single channel.

    :meth:`step` consumes one bit and returns the reconstructed unsigned
    8-bit PCM sample.  All state lives on the instance, which is what lets
    the decoder continue seamlessly across packet boundaries.
    """

    __slots__ = ("charge", "strength", "filtered", "prev_bit")

    def __init__(self):
        self.reset()

    def reset(self):
        self.charge = 0
        self.strength = 0
        self.filtered = 0
        self.prev_bit = 0

    def step(self, bit):
        bit = 1 if bit else 0

        # The charge integrates the bit stream.  A bit that has to cross zero
        # takes the larger step, so even a charge resting exactly on zero is
        # always moved by the next bit -- the anti-stall rule.
        if bit:
            if self.charge < 0:
                self.charge += CHARGE_STEP_CROSS
            else:
                self.charge += CHARGE_STEP
            self.charge = min(self.charge, CHARGE_MAX)
        else:
            if self.charge > 0:
                self.charge -= CHARGE_STEP_CROSS
            else:
                self.charge -= CHARGE_STEP
            self.charge = max(self.charge, CHARGE_MIN)

        # Anti-ringing: a bit that continues the run strengthens the
        # response, a bit that reverses it keeps only three quarters of it,
        # so a fast alternation cannot reinforce itself.
        if bit == self.prev_bit:
            self.strength = min(self.strength + STRENGTH_STEP, STRENGTH_MAX)
        else:
            self.strength = max(
                _trunc_div(self.strength * (STRENGTH_DECAY - 1), STRENGTH_DECAY),
                STRENGTH_MIN,
            )
        self.prev_bit = bit

        # First-order low-pass over the response, kept in signed 8-bit range,
        # then offset to unsigned PCM.
        response = self.charge * self.strength
        self.filtered += _trunc_div(response - self.filtered, FILTER_DIV)
        self.filtered = _clamp(self.filtered, FILTER_MIN, FILTER_MAX)
        return self.filtered + PCM_MIDPOINT


class DfpwmDecoder:
    """Packet oriented DFPWM1a decoder.

    One :class:`ChannelDecoder` per channel is reused for every packet, so
    the adaptive state and the filter continue across packet borders.  Output
    samples are interleaved frame by frame, channel 0 first.
    """

    def __init__(self, channels=1):
        if channels < 1:
            raise DfpwmError("invalid channel count")
        self.channels = channels
        self.state = [ChannelDecoder() for _ in range(channels)]
        self._phase = 0

    def reset(self):
        for state in self.state:
            state.reset()
        self._phase = 0

    def sample_count(self, size):
        """Number of PCM samples produced by ``size`` packed bytes."""
        return size * BITS_PER_BYTE

    def check_packet(self, size):
        """Reject packets that are not a whole number of interleaved frames."""
        if size == 0:
            raise DfpwmError("empty packet")
        samples = self.sample_count(size)
        if samples % self.channels:
            raise DfpwmError(
                "packet of %d samples is not a whole number of %d-channel frames"
                % (samples, self.channels)
            )

    def decode_packet(self, payload):
        """Decode one packet payload into interleaved unsigned 8-bit PCM."""
        self.check_packet(len(payload))
        states = self.state
        channels = self.channels
        phase = self._phase
        out = bytearray(len(payload) * BITS_PER_BYTE)
        index = 0
        for value in payload:
            # Least significant bit first.
            for _ in range(BITS_PER_BYTE):
                out[index] = states[phase].step(value & 1)
                value >>= 1
                index += 1
                phase += 1
                if phase == channels:
                    phase = 0
        self._phase = phase
        return bytes(out)

    def decode_packets(self, packets):
        """Decode an iterable of packet payloads into one PCM bytearray."""
        pcm = bytearray()
        for payload in packets:
            pcm += self.decode_packet(payload)
        return bytes(pcm)


def parse(data):
    """Decode a whole DFPWM1a pack and summarise its PCM samples."""
    if len(data) < 16 or data[:8] != MAGIC:
        raise DfpwmError("not a DFPWM1a pack")
    rate, channels, reserved, count = struct.unpack_from("<HBBI", data, 8)
    if rate == 0 or channels == 0 or reserved != 0:
        raise DfpwmError("invalid DFPWM1a header")
    decoder = DfpwmDecoder(channels)
    pcm = bytearray()
    pos = 16
    for _ in range(count):
        if pos + 4 > len(data):
            raise DfpwmError("packet table truncated")
        size = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + size > len(data):
            raise DfpwmError("packet payload truncated")
        pcm += decoder.decode_packet(data[pos:pos + size])
        pos += size
    pcm = bytes(pcm)
    return {
        "rate": rate,
        "channels": channels,
        "samples_per_channel": len(pcm) // channels,
        "bytes": len(pcm),
        "head": list(pcm[:8]),
        "tail": list(pcm[-4:]),
        "crc32": "%08x" % zlib.crc32(pcm),
    }
