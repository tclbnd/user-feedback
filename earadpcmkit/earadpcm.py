"""Electronic Arts ADPCM_EA_R1 / ADPCM_EA_R2 / ADPCM_EA_R3 audio decoder.

The packet/subframe layout and the second-order prediction loop follow the
native EA decoder in FFmpeg ``libavcodec/adpcm.c``
(``AV_CODEC_ID_ADPCM_EA_R1`` / ``_R2`` / ``_R3``):

* R1 - every packet carries a per-channel offset table and inline initial
  predictor samples; decoder state is (re)seeded from each packet, so no
  state survives a packet boundary.
* R2 - fixed (channels+1)*4 byte header; the two predictor samples live in
  decoder context and are carried across packets.  Subframes for the two
  channels are interleaved block by block.
* R3 - like R2 but the whole packet (header words, inline PCM) is big
  endian, ADPCM nibbles are consumed low-then-high, and a control byte of
  ``0xFE`` introduces an uncompressed escape block of 28 raw 16-bit samples.
"""
import struct
import zlib


class EarAdpcmError(ValueError):
    pass


# FFmpeg adpcm.c: ff_adpcm_ima_coef_table indices used by the EA variants.
EA_ADPCM_TABLE = (
    0, 240, 460, 392,
    0, 0, -208, -220,
    0, 1, 3, 4,
    7, 8, 10, 11,
    0, -1, -3, -4,
)

VARIANT_NAMES = {1: "r1", 2: "r2", 3: "r3"}

# One EA subframe always expands to 28 PCM samples; its ADPCM payload is
# 14 bytes preceded by a single control byte.
SAMPLES_PER_BLOCK = 28
ADPCM_BLOCK_BYTES = 15
ESCAPE_CONTROL = 0xFE
ESCAPE_BLOCK_BYTES = 1 + SAMPLES_PER_BLOCK * 2


def _clip16(val: int) -> int:
    return max(-32768, min(32767, val))


def _sign4(nib: int) -> int:
    nib &= 0x0F
    return nib - 16 if nib >= 8 else nib


class _Reader:
    """Bounds-checked random/sequential reader over one raw packet."""

    def __init__(self, pkt: bytes):
        self.pkt = pkt
        self.size = len(pkt)

    def u8(self, off: int) -> int:
        if off < 0 or off + 1 > self.size:
            raise EarAdpcmError("truncated packet/subframe")
        return self.pkt[off]

    def s16(self, off: int, big: bool) -> int:
        if off < 0 or off + 2 > self.size:
            raise EarAdpcmError("truncated packet/subframe")
        return struct.unpack_from(">h" if big else "<h", self.pkt, off)[0]

    def u32(self, off: int, big: bool) -> int:
        if off < 0 or off + 4 > self.size:
            raise EarAdpcmError("truncated packet/subframe")
        return struct.unpack_from(">I" if big else "<I", self.pkt, off)[0]


def _decode_adpcm_block(rd: _Reader, off: int, cur: int, prev: int,
                        swap_nibbles: bool):
    """Decode one 15-byte ADPCM subframe (28 samples), FFmpeg semantics."""
    ctrl = rd.u8(off)
    if ctrl == ESCAPE_CONTROL:
        raise EarAdpcmError("unexpected escape block in R1/R2 packet")
    index = ctrl >> 4
    # index 0..4 are the only coefficient pairs defined for EA ADPCM.
    if index > 4:
        raise EarAdpcmError("invalid ADPCM coefficient index")
    c1 = EA_ADPCM_TABLE[index]
    c2 = EA_ADPCM_TABLE[index + 4]
    shift = 20 - (ctrl & 0x0F)

    out = []
    for i in range(14):
        byte = rd.u8(off + 1 + i)
        nibbles = ((byte & 0x0F, byte >> 4) if swap_nibbles
                   else (byte >> 4, byte & 0x0F))
        for nib in nibbles:
            nxt = _clip16(
                ((_sign4(nib) << shift) + cur * c1 + prev * c2) >> 8
            )
            prev, cur = cur, nxt
            out.append(cur)
    return out, cur, prev, off + ADPCM_BLOCK_BYTES


def _decode_escape_block(rd: _Reader, off: int, big: bool):
    """R3-only: 28 raw big-endian 16-bit PCM samples, no prediction."""
    if rd.u8(off) != ESCAPE_CONTROL:
        raise EarAdpcmError("invalid R3 escape block marker")
    base = off + 1
    out = []
    for i in range(SAMPLES_PER_BLOCK):
        out.append(rd.s16(base + 2 * i, big))
    # FFmpeg seeds the predictor with the last two raw samples.
    cur, prev = out[-1], out[-2]
    return out, cur, prev, off + ESCAPE_BLOCK_BYTES


def _decode_r1_packet(rd: _Reader, channels: int, big: bool, swap: bool):
    """R1: per-channel offset table + inline predictor seed samples."""
    base_hdr = (channels + 1) * 4
    coded = rd.u32(0, big)
    if coded <= 0 or coded % SAMPLES_PER_BLOCK:
        raise EarAdpcmError("invalid R1 sample count")
    n_blocks = coded // SAMPLES_PER_BLOCK

    planar = [[] for _ in range(channels)]
    region_size = 4 + n_blocks * ADPCM_BLOCK_BYTES
    starts = []
    for ch in range(channels):
        region = rd.u32(4 + 4 * ch, big)
        start = base_hdr + region
        # Each channel region holds a 4-byte seed pair then its blocks.
        if start < base_hdr or start + region_size > rd.size:
            raise EarAdpcmError("invalid R1 channel offset")
        starts.append(start)

    # The channel regions must tile the packet exactly: no overlap, no gap,
    # no trailing bytes.  FFmpeg's EA R1 layout stores regions back-to-back.
    order = sorted(range(channels), key=lambda c: starts[c])
    if starts[order[0]] != base_hdr:
        raise EarAdpcmError("invalid R1 channel offset")
    for idx in range(1, channels):
        if starts[order[idx]] != starts[order[idx - 1]] + region_size:
            raise EarAdpcmError("invalid R1 channel offset")
    if starts[order[-1]] + region_size != rd.size:
        raise EarAdpcmError("trailing bytes in R1 packet")

    for ch in range(channels):
        start = starts[ch]
        cur = rd.s16(start, big)
        prev = rd.s16(start + 2, big)
        p = start + 4
        for _ in range(n_blocks):
            blk, cur, prev, p = _decode_adpcm_block(
                rd, p, cur, prev, swap
            )
            planar[ch].extend(blk)
    return planar, coded


def _decode_r2r3_packet(rd: _Reader, channels: int, big: bool, swap: bool,
                        escape_ok: bool, state):
    """R2/R3: fixed header, cross-packet state, interleaved subframes."""
    base_hdr = (channels + 1) * 4
    coded = rd.u32(0, big)
    if coded <= 0 or coded % SAMPLES_PER_BLOCK:
        raise EarAdpcmError("invalid sample count")
    n_blocks = coded // SAMPLES_PER_BLOCK

    planar = [[] for _ in range(channels)]
    p = base_hdr
    for _bn in range(n_blocks):
        for ch in range(channels):
            cur, prev = state[ch]
            ctrl = rd.u8(p)
            if escape_ok and ctrl == ESCAPE_CONTROL:
                blk, cur, prev, p = _decode_escape_block(rd, p, big)
            else:
                blk, cur, prev, p = _decode_adpcm_block(
                    rd, p, cur, prev, swap
                )
            planar[ch].extend(blk)
            state[ch] = (cur, prev)

    if p != rd.size:
        raise EarAdpcmError("trailing bytes in packet")
    return planar, coded


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise EarAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"EARADPCM":
        raise EarAdpcmError("invalid EARADPCM header")

    variant, channels, sample_rate, packet_count = struct.unpack_from(
        "<BBHI", buf, 8
    )
    if variant not in VARIANT_NAMES:
        raise EarAdpcmError("unsupported EA ADPCM variant")
    if channels not in (1, 2):
        raise EarAdpcmError("unsupported channel count")
    if sample_rate == 0:
        raise EarAdpcmError("sample rate must be non-zero")

    big = variant == 3
    swap_nibbles = variant == 3
    escape_ok = variant == 3

    # R2/R3 predictor state, carried across packets (R1 reseeds per packet).
    state = [(0, 0) for _ in range(channels)]

    planar = [[] for _ in range(channels)]
    per_ch_total = 0
    pos = 16

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise EarAdpcmError("truncated packet length")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len < (channels + 1) * 4 or pos + pkt_len > len(buf):
            raise EarAdpcmError("truncated packet")
        pkt = buf[pos:pos + pkt_len]
        pos += pkt_len
        rd = _Reader(pkt)

        if variant == 1:
            ch_pcm, coded = _decode_r1_packet(
                rd, channels, big, swap_nibbles
            )
        else:
            ch_pcm, coded = _decode_r2r3_packet(
                rd, channels, big, swap_nibbles, escape_ok, state
            )

        for ch in range(channels):
            if len(ch_pcm[ch]) != coded:
                raise EarAdpcmError("invalid decoded sample count")
            planar[ch].extend(ch_pcm[ch])
        per_ch_total += coded

    if pos != len(buf):
        raise EarAdpcmError("trailing bytes after final packet")

    if channels == 1:
        samples = planar[0]
    else:
        samples = [
            s for frame in zip(planar[0], planar[1]) for s in frame
        ]

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "variant": VARIANT_NAMES[variant],
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch_total,
        "duration": round(per_ch_total / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }

