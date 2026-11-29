"""Electronic Arts ADPCM (ADPCM_EA) 2nd-order predictive audio decoder.

The bitstream follows the FFmpeg ``ADPCM_EA`` (``adpcm_ea_expanded``)
convention.  Each raw packet begins with a 12-byte little-endian frame header:

* u32 ``nb_samples`` -- number of decoded frames; always a multiple of 28,
  one 28-sample piece per chunk;
* for stereo, four s16 history words ``left[s1, s2]`` / ``right[s1, s2]``;
  for mono two s16 history words ``s1, s2`` followed by 4 padding bytes.

Stereo packets hold 30-byte pieces (2 factor bytes + 28 interleaved nibble
bytes), mono packets hold 15-byte pieces (1 factor byte + 14 nibble bytes).
Every piece reconstructs exactly 28 samples per channel with the second-order
predictor

    predict = ((s1 * c1) + (s2 * c2) + 0x80) >> 8   # rounded right shift
    sample  = clip_s16(predict + sign_extend_4(nibble) << shift)

using the Q8 fixed-point coefficient table shared with FFmpeg.
"""
import struct
import zlib

CONTAINER_MAGIC = b"EADP"
CONTAINER_HEADER_SIZE = 12
PACKET_HEADER_SIZE = 12
SAMPLES_PER_PIECE = 28
MONO_PIECE_SIZE = 15
STEREO_PIECE_SIZE = 30
SAMPLE_MIN = -32768
SAMPLE_MAX = 32767

# FFmpeg adpcm_ea_coef: second-order predictor coefficients (Q8 fixed point).
ADPCM_EA_COEFFICIENTS = (
    (0, 0),
    (240, 0),
    (460, -208),
    (392, -232),
    (480, -232),
    (334, -153),
    (470, -204),
    (432, -252),
    (422, -236),
    (296, -136),
    (300, -160),
    (342, -166),
    (308, -148),
    (312, -152),
    (288, -136),
)


class EaAdpcmError(ValueError):
    pass


def _extract_nibbles(data: bytes) -> list:
    """Return the 28 high-then-low 4-bit codes from 14 nibble bytes."""
    nibbles = []
    for byte in data:
        nibbles.append((byte >> 4) & 0x0F)
        nibbles.append(byte & 0x0F)
    return nibbles


def _decode_piece(
    factor: int,
    nibbles: list,
    prev1: int,
    prev2: int,
    mono: bool,
) -> list:
    """Decode one 28-sample channel piece.

    The stereo factor byte stores the coefficient index in the high nibble and
    the shift index in the low nibble.  Mono compresses the shift index into
    the high nibble, leaving the coefficient index in the low nibble.
    """
    if mono:
        coeff_index = factor & 0x0F
        shift_index = factor >> 4
    else:
        coeff_index = factor >> 4
        shift_index = factor & 0x0F
    if coeff_index >= len(ADPCM_EA_COEFFICIENTS):
        raise EaAdpcmError(
            "coefficient index %d out of range (0..%d)"
            % (coeff_index, len(ADPCM_EA_COEFFICIENTS) - 1)
        )
    if not 0 <= shift_index <= 0x0F:
        raise EaAdpcmError("shift index %d out of range (0..15)" % shift_index)

    coeff1, coeff2 = ADPCM_EA_COEFFICIENTS[coeff_index]
    samples = []
    for code in nibbles:
        # Sign-extend the 4-bit two's-complement residual.
        if code & 0x08:
            code -= 16
        predictor = ((prev1 * coeff1) + (prev2 * coeff2) + 0x80) >> 8
        sample = predictor + (code << shift_index)
        if sample > SAMPLE_MAX:
            sample = SAMPLE_MAX
        elif sample < SAMPLE_MIN:
            sample = SAMPLE_MIN
        samples.append(sample)
        prev2, prev1 = prev1, sample
    return samples, prev1, prev2


def _decode_packet(packet: bytes, channels: int) -> tuple:
    """Decode one raw FFmpeg ADPCM_EA packet into interleaved PCM samples."""
    if len(packet) < PACKET_HEADER_SIZE:
        raise EaAdpcmError(
            "packet shorter than %d-byte header (%d bytes)"
            % (PACKET_HEADER_SIZE, len(packet))
        )

    nb_samples = struct.unpack_from("<I", packet, 0)[0]
    if nb_samples == 0 or nb_samples % SAMPLES_PER_PIECE != 0:
        raise EaAdpcmError(
            "sample count %d is not a positive %d-sample-aligned value"
            % (nb_samples, SAMPLES_PER_PIECE)
        )

    piece_count = nb_samples // SAMPLES_PER_PIECE
    piece_size = MONO_PIECE_SIZE if channels == 1 else STEREO_PIECE_SIZE
    expected_size = PACKET_HEADER_SIZE + piece_count * piece_size
    if len(packet) != expected_size:
        raise EaAdpcmError(
            "packet length %d does not match expected %d bytes for %d pieces"
            % (len(packet), expected_size, piece_count)
        )

    if channels == 1:
        prev1, prev2 = struct.unpack_from("<hh", packet, 4)
        left_state = [prev1, prev2]
        right_state = None
    else:
        left1, left2, right1, right2 = struct.unpack_from("<hhhh", packet, 4)
        left_state = [left1, left2]
        right_state = [right1, right2]

    body = packet[PACKET_HEADER_SIZE:]
    pcm = []
    offset = 0
    for _ in range(piece_count):
        if channels == 1:
            factor = body[offset]
            nibbles = _extract_nibbles(body[offset + 1:offset + MONO_PIECE_SIZE])
            decoded, left_state[0], left_state[1] = (
                _decode_piece(factor, nibbles, left_state[0], left_state[1], True)
            )
            pcm.extend(decoded)
            offset += MONO_PIECE_SIZE
        else:
            left_factor = body[offset]
            right_factor = body[offset + 1]
            nibble_bytes = body[offset + 2:offset + STEREO_PIECE_SIZE]
            all_nibbles = _extract_nibbles(nibble_bytes)
            left_nibbles = all_nibbles[0::2]
            right_nibbles = all_nibbles[1::2]
            left_decoded, left_state[0], left_state[1] = _decode_piece(
                left_factor, left_nibbles, left_state[0], left_state[1], False
            )
            right_decoded, right_state[0], right_state[1] = _decode_piece(
                right_factor, right_nibbles, right_state[0], right_state[1], False
            )
            for index in range(SAMPLES_PER_PIECE):
                pcm.append(left_decoded[index])
                pcm.append(right_decoded[index])
            offset += STEREO_PIECE_SIZE

    return pcm, nb_samples


def parse(data: bytes) -> dict:
    """Parse an ``.eadp`` container and decode every ADPCM_EA packet."""
    if not isinstance(data, (bytes, bytearray)):
        raise EaAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < CONTAINER_HEADER_SIZE or buf[:4] != CONTAINER_MAGIC:
        raise EaAdpcmError("missing EADP container header")

    channels, _reserved, sample_rate, num_packets = struct.unpack_from(
        "<BBHI", buf, 4
    )
    if channels not in (1, 2):
        raise EaAdpcmError("unsupported channel count %d (expected 1 or 2)" % channels)
    if sample_rate == 0:
        raise EaAdpcmError("sample rate must be non-zero")
    if num_packets == 0:
        raise EaAdpcmError("container declares no packets")

    offset = CONTAINER_HEADER_SIZE
    interleaved = []
    total_frames = 0
    for packet_index in range(num_packets):
        if offset + 4 > len(buf):
            raise EaAdpcmError(
                "truncated packet length prefix at packet %d" % packet_index
            )
        (packet_len,) = struct.unpack_from("<I", buf, offset)
        offset += 4
        if packet_len < PACKET_HEADER_SIZE:
            raise EaAdpcmError(
                "packet %d length %d smaller than %d-byte header"
                % (packet_index, packet_len, PACKET_HEADER_SIZE)
            )
        if offset + packet_len > len(buf):
            raise EaAdpcmError(
                "truncated payload at packet %d: need %d bytes, have %d"
                % (packet_index, packet_len, len(buf) - offset)
            )
        packet = buf[offset:offset + packet_len]
        offset += packet_len

        pcm, nb_frames = _decode_packet(packet, channels)
        interleaved.extend(pcm)
        total_frames += nb_frames

    if offset != len(buf):
        raise EaAdpcmError(
            "%d trailing byte(s) after final packet" % (len(buf) - offset)
        )

    pcm_bytes = struct.pack("<%dh" % len(interleaved), *interleaved)
    peak = max((abs(sample) for sample in interleaved), default=0)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": total_frames,
        "duration": round(total_frames / sample_rate, 6),
        "peak": peak,
        "crc32": format(zlib.crc32(pcm_bytes) & 0xFFFFFFFF, "08x"),
        "first_samples": interleaved[:8],
    }
