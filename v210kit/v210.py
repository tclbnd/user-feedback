"""Broadcast 10-bit 4:2:2 v210 uncompressed video decoder.

Follows the FFmpeg ``v210dec`` conventions:

* 6 pixels are packed into a 16-byte group (4 little-endian uint32 words,
  12 10-bit samples in ``U0 Y0 V0 Y1 U1 Y2 V1 Y3 U2 Y4 V2 Y5`` order).
* Rows of arbitrary width end with a partial group carrying 1..5 tail
  pixels (asymmetric tail unpacking).
* Byte stride auto-detection: exact ``width * 8 / 3`` for widths that are
  multiples of 48 (default), 24, 12 or 6 pixels, otherwise the row is
  padded up to whole 48-pixel blocks (``((width + 47) // 48) * 128``).
* ``custom_stride`` header field: ``> 0`` explicit byte stride,
  ``< 0`` strideless (rows packed back to back with no padding).
* ``bxy2`` streams carry no row stride and fall back to strideless mode.
* ``C210`` frames are prefixed with a 64-byte ``INFO`` block that is
  skipped before decoding.
"""
import struct
import zlib


class V210Error(ValueError):
    pass


GROUP_BYTES = 16          # bytes per 6-pixel group
C210_INFO_SIZE = 64       # C210 per-frame INFO prefix
_INFO_MAGIC = b"INFO"
_VALID_FOURCC = ("v210", "C210", "bxy2")
_GROUP4 = struct.Struct("<IIII")

# Sample positions inside one 16-byte group (U0 Y0 V0 Y1 U1 Y2 V1 Y3 U2 Y4 V2 Y5).
_LUMA_POS = (1, 3, 5, 7, 9, 11)
_U_POS = (0, 4, 8)
_V_POS = (2, 6, 10)


def _row_bytes(width):
    """Bytes of 16-byte groups actually used by one row of ``width`` pixels."""
    return ((width + 5) // 6) * GROUP_BYTES


def _auto_stride(width):
    """FFmpeg v210dec stride auto-detection for a given pixel width."""
    for align in (48, 24, 12, 6):
        if width % align == 0:
            return width * 8 // 3
    return ((width + 47) // 48) * 128


def _decode_row(pkt, off, width, fy, fu, fv):
    """Unpack one row of ``width`` pixels from ``pkt`` starting at ``off``."""
    full, tail = divmod(width, 6)
    pos = off
    for _ in range(full):
        w0, w1, w2, w3 = _GROUP4.unpack_from(pkt, pos)
        pos += GROUP_BYTES
        fu.append(w0 & 0x3FF)
        fy.append((w0 >> 10) & 0x3FF)
        fv.append((w0 >> 20) & 0x3FF)
        fy.append(w1 & 0x3FF)
        fu.append((w1 >> 10) & 0x3FF)
        fy.append((w1 >> 20) & 0x3FF)
        fv.append(w2 & 0x3FF)
        fy.append((w2 >> 10) & 0x3FF)
        fu.append((w2 >> 20) & 0x3FF)
        fy.append(w3 & 0x3FF)
        fv.append((w3 >> 10) & 0x3FF)
        fy.append((w3 >> 20) & 0x3FF)
    if tail:
        # Asymmetric tail: the final group holds only ``tail`` valid luma
        # samples and ceil(tail / 2) valid chroma pairs.
        w0, w1, w2, w3 = _GROUP4.unpack_from(pkt, pos)
        vals = (
            w0 & 0x3FF, (w0 >> 10) & 0x3FF, (w0 >> 20) & 0x3FF,
            w1 & 0x3FF, (w1 >> 10) & 0x3FF, (w1 >> 20) & 0x3FF,
            w2 & 0x3FF, (w2 >> 10) & 0x3FF, (w2 >> 20) & 0x3FF,
            w3 & 0x3FF, (w3 >> 10) & 0x3FF, (w3 >> 20) & 0x3FF,
        )
        pairs = (tail + 1) // 2
        fy.extend(vals[i] for i in _LUMA_POS[:tail])
        fu.extend(vals[i] for i in _U_POS[:pairs])
        fv.extend(vals[i] for i in _V_POS[:pairs])


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise V210Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:4] != b"V210":
        raise V210Error("missing V210 container header")
    fourcc = buf[4:8].decode("latin1")
    if fourcc not in _VALID_FOURCC:
        raise V210Error(f"unsupported fourcc {fourcc!r}")
    width, height, custom_stride, num_frames = struct.unpack_from("<HHhH", buf, 8)
    if width <= 0 or height <= 0:
        raise V210Error("invalid dimensions")

    row_bytes = _row_bytes(width)
    strideless = custom_stride < 0 or fourcc == "bxy2"
    if strideless:
        if custom_stride > 0:
            raise V210Error("bxy2 streams are strideless and reject an explicit custom_stride")
        if width % 2:
            raise V210Error("strideless mode requires an even width")
        stride = 0
        step = row_bytes
    elif custom_stride > 0:
        if custom_stride % GROUP_BYTES:
            raise V210Error("custom_stride must be a multiple of 16 bytes")
        if custom_stride < row_bytes:
            raise V210Error("custom_stride too small for frame width")
        stride = step = custom_stride
    else:
        stride = step = _auto_stride(width)

    pos = 16
    all_y = bytearray()
    all_u = bytearray()
    all_v = bytearray()
    first_y = []
    strides = []
    info_skipped = 0
    for _ in range(num_frames):
        if pos + 4 > len(buf):
            raise V210Error("truncated frame size table")
        fsize = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + fsize > len(buf):
            raise V210Error("truncated frame packet")
        pkt = buf[pos : pos + fsize]
        pos += fsize
        if fourcc == "C210":
            if len(pkt) < C210_INFO_SIZE or pkt[:4] != _INFO_MAGIC:
                raise V210Error("C210 frame missing 64-byte INFO prefix")
            pkt = pkt[C210_INFO_SIZE:]
            info_skipped += 1
        if len(pkt) < step * (height - 1) + row_bytes:
            raise V210Error("frame packet too small for declared geometry")
        fy, fu, fv = [], [], []
        for r in range(height):
            _decode_row(pkt, r * step, width, fy, fu, fv)
        if not first_y:
            first_y = fy[:8]
        strides.append(stride)
        all_y.extend(struct.pack(f"<{len(fy)}H", *fy))
        all_u.extend(struct.pack(f"<{len(fu)}H", *fu))
        all_v.extend(struct.pack(f"<{len(fv)}H", *fv))
    planes = bytes(all_y) + bytes(all_u) + bytes(all_v)
    return {
        "fourcc": fourcc,
        "width": width,
        "height": height,
        "frames": num_frames,
        "strides": strides,
        "info_skipped": info_skipped,
        "first_y": first_y,
        "y_crc32": f"{zlib.crc32(all_y) & 0xFFFFFFFF:08x}",
        "u_crc32": f"{zlib.crc32(all_u) & 0xFFFFFFFF:08x}",
        "v_crc32": f"{zlib.crc32(all_v) & 0xFFFFFFFF:08x}",
        "crc32": f"{zlib.crc32(planes) & 0xFFFFFFFF:08x}",
    }
