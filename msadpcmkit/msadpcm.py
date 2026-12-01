"""Microsoft ADPCM (ADPCM_MS) container parser and audio decoder."""
import struct
import zlib


class MsAdpcmError(ValueError):
    pass


ADAPTATION_TABLE = (
    230, 230, 230, 230, 307, 409, 512, 614,
    768, 614, 512, 409, 307, 230, 230, 230,
)

#: Predictor coefficient pairs from the Microsoft ADPCM specification.
ADAPT_COEFF1 = (64, 128, 0, 48, 60, 115, 98)
ADAPT_COEFF2 = (0, -64, 0, 16, 0, -52, -58)

PREDICTOR_COUNT = len(ADAPT_COEFF1)
MIN_DELTA = 16
HEADER_BYTES_PER_CHANNEL = 7


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def _expand_nibble(st: list, nibble: int) -> int:
    # Nibbles are two's-complement: 0..7 are non-negative, 8..15 are negative.
    snib = nibble - 16 if nibble & 0x08 else nibble
    pred = ((st[3] * st[0] + st[4] * st[1]) >> 6) + snib * st[2]
    sample = _clip_s16(pred)
    st[4] = st[3]
    st[3] = sample
    st[2] = max(MIN_DELTA, (ADAPTATION_TABLE[nibble] * st[2]) >> 8)
    return sample


def _check_predictor(predictor: int) -> int:
    """Reject out-of-range predictor indices instead of silently wrapping them."""
    if predictor >= PREDICTOR_COUNT:
        raise MsAdpcmError(f"invalid block predictor {predictor}")
    return predictor


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MsAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 20 or buf[:8] != b"MSADPCM0":
        raise MsAdpcmError("invalid MSADPCM0 header")

    channels, block_align, sample_rate, data_size = struct.unpack_from("<HHII", buf, 8)
    if channels not in (1, 2):
        raise MsAdpcmError("invalid channel count")
    if sample_rate == 0:
        raise MsAdpcmError("invalid stream parameters")
    hdr_bytes = HEADER_BYTES_PER_CHANNEL * channels
    if block_align < hdr_bytes:
        raise MsAdpcmError("invalid block_align")
    if 20 + data_size != len(buf):
        raise MsAdpcmError("payload size mismatch")

    payload = buf[20:]
    samples = []
    block_count = 0
    pos = 0
    while pos < data_size:
        end = min(pos + block_align, data_size)
        blk = payload[pos:end]
        pos = end
        if len(blk) < hdr_bytes:
            raise MsAdpcmError("truncated trailing block header")

        if channels == 1:
            p0 = _check_predictor(blk[0])
            d0, s1_0, s2_0 = struct.unpack_from("<hhh", blk, 1)
            st0 = [ADAPT_COEFF1[p0], ADAPT_COEFF2[p0], d0, s1_0, s2_0]
            # sample2 precedes sample1 in time, so it is emitted first.
            samples.append(s2_0)
            samples.append(s1_0)
            for b in blk[HEADER_BYTES_PER_CHANNEL:]:
                samples.append(_expand_nibble(st0, b >> 4))
                samples.append(_expand_nibble(st0, b & 0x0F))
        else:
            # Stereo headers are field-major: predictors, deltas, sample1s, sample2s.
            p0 = _check_predictor(blk[0])
            p1 = _check_predictor(blk[1])
            d0, d1 = struct.unpack_from("<hh", blk, 2)
            s1_0, s1_1 = struct.unpack_from("<hh", blk, 6)
            s2_0, s2_1 = struct.unpack_from("<hh", blk, 10)
            st0 = [ADAPT_COEFF1[p0], ADAPT_COEFF2[p0], d0, s1_0, s2_0]
            st1 = [ADAPT_COEFF1[p1], ADAPT_COEFF2[p1], d1, s1_1, s2_1]
            samples.append(s2_0)
            samples.append(s2_1)
            samples.append(s1_0)
            samples.append(s1_1)
            for b in blk[HEADER_BYTES_PER_CHANNEL * 2:]:
                # High nibble carries the left channel, low nibble the right.
                samples.append(_expand_nibble(st0, b >> 4))
                samples.append(_expand_nibble(st1, b & 0x0F))
        block_count += 1

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "blocks": block_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
