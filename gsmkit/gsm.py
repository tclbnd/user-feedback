"""ETSI GSM 06.10 & MS-GSM (.gsm): RPE-LTP full-rate speech decoder.

The module decodes the small container format documented in ``README.md``.
Each container holds one or more packets; every packet carries either one
standard ETSI GSM 06.10 frame (33 bytes, big-endian bit packing, 160 PCM
samples) or one Microsoft-GSM style double frame (41..65 bytes, little-endian
bit packing, two 160-sample frames = 320 PCM samples).

The decode chain follows GSM 06.10:

    bit unpacking -> LAR inverse quantisation + four-segment interpolation
    -> RPE grid reconstruction / APCM dequantisation
    -> RPE-LTP long-term synthesis
    -> 8th order lattice short-term synthesis
    -> de-emphasis, clipping and low-3-bits output quantization

Decoder memory (LAR history, LTP excitation history, lattice state and the
de-emphasis state) is kept on a :class:`GsmDecoder` and therefore carries
across frames and packets.
"""
import math
import struct
import zlib

from .tables import APCM_BITS, DEQUANT_TAB, LONG_TERM_GAIN, REQUANT_TAB

MAGIC = b"GSM0610A"
GSM_BLOCK_SIZE = 33          # standard ETSI frame: 260 parameter bits -> 33 bytes
MS_DEFAULT_BLOCK = 65       # MS double frame: two 260-ish bit frames -> 65 bytes
MS_BLOCK_STEP = 3
MS_BLOCK_MIN = 41
MS_BLOCK_MAX = 65

FRAME_SAMPLES = 160          # one 20 ms GSM frame @ 8 kHz
SUBFRAME_SAMPLES = 40        # four 5 ms subframes per frame
SUBFRAMES = 4
RPE_COUNT = 13               # RPE grid samples per subframe
LAR_ORDER = 8
LAR_BITS = (6, 6, 5, 5, 4, 4, 3, 3)

# GSM 06.10 output de-emphasis filter coefficient (the encoder pre-emphasis
# uses 0.85; the decoder inverse filter is y[n] = x[n] + 0.85*y[n-1]).
DEEMPH_COEF = 0.85
# Long-term gain table levels are Q15 fixed point.
LT_GAIN_SCALE = 32768.0

PCM_MIN = -32768
PCM_MAX = 32767
# The task contract asks for the three low bits of every output sample to be
# cleared (13-bit effective PCM) after clipping.
OUTPUT_MASK = ~0x0007


class GsmError(ValueError):
    pass


class BitReader:
    """Sequential bit reader over a byte buffer.

    ``lsb=False`` implements the big-endian / MSB-first packing used by the
    standard 33-byte GSM frame (the first bit of the stream is the most
    significant bit of the first field).  ``lsb=True`` implements the
    little-endian / LSB-first packing used by the MS-GSM double frame (the
    first bit is the least significant bit of the first field), matching
    ``int.from_bytes(buf, "little")`` cursor semantics.
    """

    __slots__ = ("data", "bit_pos", "lsb")

    def __init__(self, data, lsb=False):
        self.data = data
        self.bit_pos = 0
        self.lsb = lsb

    def read(self, n):
        if n == 0:
            return 0
        total = len(self.data) * 8
        if self.bit_pos + n > total:
            raise GsmError("GSM bitstream truncated")
        value = 0
        data = self.data
        pos = self.bit_pos
        if self.lsb:
            for i in range(n):
                byte = data[pos >> 3]
                bit = (byte >> (pos & 7)) & 1
                value |= bit << i
                pos += 1
        else:
            for _ in range(n):
                byte = data[pos >> 3]
                bit = (byte >> (7 - (pos & 7))) & 1
                value = (value << 1) | bit
                pos += 1
        self.bit_pos = pos
        return value

    def byte_aligned(self):
        return (self.bit_pos & 7) == 0


def ms_apcm_mode(packet_len):
    """Map an MS packet length (41..65 step 3) to an APCM_BITS mode (0..8).

    A 65-byte block carries two full 260-bit frames (mode 0, every RPE sample
    uses 3 bits).  Shrinking the block by three bytes removes 24 bits per
    double frame, which is exactly one APCM allocation step in
    :data:`gsmkit.tables.APCM_BITS`; hence ``mode = (65 - n) // 3``.
    """
    if packet_len < MS_BLOCK_MIN or packet_len > MS_BLOCK_MAX:
        raise GsmError("invalid MS-GSM block length %d" % packet_len)
    if (MS_BLOCK_MAX - packet_len) % MS_BLOCK_STEP != 0:
        raise GsmError("invalid MS-GSM block length %d" % packet_len)
    return (MS_BLOCK_MAX - packet_len) // MS_BLOCK_STEP


def decode_lar(larc):
    """Inverse quantise the eight LARc codes to log-area-ratio values.

    The GSM LAR quantisers are uniform, centred quantisers with the bit widths
    in :data:`LAR_BITS`.  Each code is mapped to its normalised reconstruction
    level in ``[-1, 1]``; :func:`lar_to_reflection` then converts the log-area
    ratio to a stable lattice reflection coefficient.
    """
    lar = []
    for code, bits in zip(larc, LAR_BITS):
        levels = 1 << bits
        # Reconstruction level of a uniform quantiser whose codes span the
        # full unsigned range and whose mid code is the zero level.
        norm = (code - (levels - 1) / 2.0) / ((levels - 1) / 2.0)
        lar.append(norm)
    return lar


def lar_to_reflection(lar):
    """Convert a decoded (and possibly interpolated) LAR to a lattice k."""
    # GSM defines LAR = log((1 + k) / (1 - k)) = 2 atanh(k) up to sign and
    # scale conventions.  The normalised LAR produced by :func:`decode_lar`
    # already lives in a small range; the factor keeps the lattice comfortably
    # inside the stable region for every legal (and synthetic) code.
    k = math.tanh(1.25 * lar)
    if k >= 1.0:
        k = 0.9999
    elif k <= -1.0:
        k = -0.9999
    return k


class GsmDecoder:
    """Stateful GSM 06.10 decoder; one instance serves a whole container."""

    def __init__(self):
        # Previous frame's decoded LAR (four-segment interpolation memory).
        self.lar_prev = [0.0] * LAR_ORDER
        # Continuous reconstructed excitation stream for LTP delays.
        self.exc_history = []
        # 8-stage lattice memory (backward residuals).
        self.lattice_state = [0.0] * LAR_ORDER
        # De-emphasis IIR state, carried across frames and packets.
        self.deemph_prev = 0.0

    # ------------------------------------------------------------------
    # Frame parameter unpacking
    # ------------------------------------------------------------------
    def unpack_frame(self, reader, mode):
        """Read one GSM frame's parameters from ``reader``.

        ``mode`` indexes :data:`APCM_BITS` (0 is the standard fixed 3-bit RPE
        allocation used by the 33-byte big-endian frame and by 65-byte MS
        blocks).
        """
        larc = [reader.read(bits) for bits in LAR_BITS]
        subframes = []
        alloc = APCM_BITS[mode]
        for s in range(SUBFRAMES):
            nc = reader.read(7)
            bc = reader.read(2)
            mc = reader.read(2)
            xmaxc = reader.read(6)
            widths = alloc[s]
            xmc = []
            for j in range(RPE_COUNT):
                bits = widths[j]
                code = reader.read(bits) if bits else 0
                # Expand a narrow APCM code to the 3-bit DEQUANT_TAB index.
                xmc.append(REQUANT_TAB[bits][code])
            subframes.append((nc, bc, mc, xmaxc, xmc))
        return larc, subframes

    # ------------------------------------------------------------------
    # Frame decoding
    # ------------------------------------------------------------------
    def decode_frame_reader(self, reader, mode=0):
        """Decode one 160-sample GSM frame whose parameters are read from
        ``reader`` (the reader may be shared by the two halves of an MS block).

        Returns 160 quantised PCM samples (low three bits cleared).  All
        decoder memory is updated in place.
        """
        larc, subframes = self.unpack_frame(reader, mode)
        lar_cur = decode_lar(larc)

        # Four-segment LAR interpolation between the previous frame and the
        # current frame.  Segment s uses weights (3-s, s+1) over 4, i.e.
        # (3,1), (2,2), (1,3), (0,4) for subframes 0..3.
        ks = []
        for s in range(SUBFRAMES):
            w_prev = SUBFRAMES - 1 - s
            w_cur = s + 1
            ks.append([
                lar_to_reflection(
                    (w_prev * self.lar_prev[i] + w_cur * lar_cur[i])
                    / SUBFRAMES
                )
                for i in range(LAR_ORDER)
            ])

        # --- RPE APCM dequantisation + grid reconstruction ---------------
        # Place the 13 dequantised grid pulses of each subframe on the RPE
        # grid (phase Mc, stride 4) in one continuous 160-sample RPE frame.
        rpe_frame = [0.0] * FRAME_SAMPLES
        for s, sf in enumerate(subframes):
            _nc, bc, mc, xmaxc, xmc = sf
            for j in range(RPE_COUNT):
                amp = float(DEQUANT_TAB[xmaxc][xmc[j]])
                pos = s * SUBFRAME_SAMPLES + mc + 4 * j
                if 0 <= pos < FRAME_SAMPLES:
                    rpe_frame[pos] = amp
                # Grid tails landing past sample 159 belong to the overlapping
                # analysis window and do not feed the current 160 outputs.

        pcm = []
        for n in range(FRAME_SAMPLES):
            s = n // SUBFRAME_SAMPLES
            nc, bc = subframes[s][0], subframes[s][1]

            # --- RPE-LTP long-term synthesis ----------------------------
            # exc[n] = rpe[n] + g(bc) * exc[n - Nc]; the already committed
            # excitation history is addressed by a negative offset.
            lt_gain = LONG_TERM_GAIN[bc] / LT_GAIN_SCALE
            if 0 < nc <= len(self.exc_history):
                prediction = lt_gain * self.exc_history[-nc]
            else:
                prediction = 0.0
            exc_n = rpe_frame[n] + prediction
            self.exc_history.append(exc_n)
            if len(self.exc_history) > 512:
                del self.exc_history[:-256]

            # --- 8th-order lattice short-term synthesis ------------------
            # All-pole lattice recurrence with persistent section state.
            f = exc_n
            state = self.lattice_state
            ki_set = ks[s]
            for i in range(LAR_ORDER):
                ki = ki_set[i]
                fi1 = f - ki * state[i]
                state[i] = ki * fi1 + state[i]
                f = fi1

            # --- De-emphasis, clipping and output quantization ----------
            y = f + DEEMPH_COEF * self.deemph_prev
            self.deemph_prev = y
            if y > PCM_MAX:
                yi = PCM_MAX
            elif y < PCM_MIN:
                yi = PCM_MIN
            else:
                yi = int(y)
            yi &= OUTPUT_MASK
            pcm.append(yi)

        # LAR memory carries to the next frame.
        self.lar_prev = lar_cur
        return pcm

    def decode_frame(self, frame, lsb=False, mode=0):
        """Decode one 160-sample frame from a standalone byte buffer."""
        return self.decode_frame_reader(BitReader(frame, lsb=lsb), mode=mode)


def _pack_pcm(samples):
    return b"".join(struct.pack("<h", v) for v in samples)


def decode_container(data):
    """Validate and decode a ``GSM0610A`` container.

    Returns ``(ms_mode, block_align, rate, samples)`` where ``samples`` is the
    full list of signed 16-bit PCM samples (low three bits cleared).
    """
    if len(data) < 16 or data[:8] != MAGIC:
        raise GsmError("not a GSM 06.10 pack")
    ms_mode, block_align, rate, count = struct.unpack_from("<BBHI", data, 8)
    if rate == 0:
        raise GsmError("invalid sample rate")
    if ms_mode not in (0, 1):
        raise GsmError("unknown GSM mode %d" % ms_mode)

    if ms_mode == 0:
        if block_align not in (0, GSM_BLOCK_SIZE):
            raise GsmError("invalid GSM block_align")
        effective_align = GSM_BLOCK_SIZE
    else:
        if block_align == 0:
            effective_align = MS_DEFAULT_BLOCK
        elif MS_BLOCK_MIN <= block_align <= MS_BLOCK_MAX and (
            MS_BLOCK_MAX - block_align
        ) % MS_BLOCK_STEP == 0:
            effective_align = block_align
        else:
            raise GsmError("invalid MS-GSM block_align")

    decoder = GsmDecoder()
    samples = []
    pos = 16
    for _ in range(count):
        if pos + 4 > len(data):
            raise GsmError("packet table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if n == 0 or pos + n > len(data):
            raise GsmError("packet payload truncated")
        packet = data[pos:pos + n]
        pos += n

        if ms_mode == 0:
            if n != GSM_BLOCK_SIZE:
                raise GsmError("standard GSM packet must be %d bytes, got %d"
                               % (GSM_BLOCK_SIZE, n))
            samples.extend(decoder.decode_frame(packet, lsb=False, mode=0))
        else:
            mode = ms_apcm_mode(n)
            # An MS block is a little-endian double frame: two 160-sample
            # frames packed back-to-back in one LSB-first bitstream.  The
            # reader (and therefore all decoder state) is shared.
            reader = BitReader(packet, lsb=True)
            for _frame in range(2):
                samples.extend(decoder.decode_frame_reader(reader, mode=mode))

    return bool(ms_mode), effective_align, rate, samples


def parse(data):
    """Parse a ``GSM0610A`` container and decode every packet.

    Returns the summary dictionary documented in ``README.md``.
    """
    ms_mode, block_align, rate, samples = decode_container(data)
    raw = _pack_pcm(samples)
    peak = max((abs(v) for v in samples), default=0)
    return {
        "ms_mode": ms_mode,
        "block_align": block_align,
        "rate": rate,
        "samples": len(samples),
        "peak": peak,
        "head": samples[:8],
        "tail": samples[-4:],
        "crc32": "%08x" % zlib.crc32(raw),
    }

