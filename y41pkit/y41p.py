"""Brooktree 12-bit YUV 4:1:1 (y41p) uncompressed video decoder.

Container framing (``.y41p``):
    12-byte little-endian header ``b"Y41P"`` followed by ``num_frames``
    frames, each prefixed by a little-endian u32 ``frame_size``.

Packed payload (FFmpeg ``y41pdec`` / Brooktree Bt848 convention):
    * Scan lines are stored bottom-up and must be flipped into a top-down
      frame buffer.
    * Every 8-pixel macro group occupies 12 bytes::

          Y0 Y1 Y2 Y3 U0 V0 Y4 Y5 Y6 Y7 U1 V1

      U0/V0 are shared by pixels 0-3 and U1/V1 by pixels 4-7 (4:1:1).
    * Rows are padded horizontally to a multiple of 8 pixels.  Padding
      luma/chroma columns are cropped so the output planes keep only the
      active columns (``width`` for Y, ``ceil(width/4)`` for U/V).
"""
import struct
import zlib

MAGIC = b"Y41P"
HEADER_SIZE = 12
FRAME_HDR_SIZE = 4
GROUP_SIZE = 12          # bytes per 8-pixel macro group
GROUP_PIXELS = 8
CHROMA_RATIO = 4         # one U/V sample covers four luma samples


class Y41pError(ValueError):
    pass


def _align8(value):
    return (value + GROUP_PIXELS - 1) // GROUP_PIXELS * GROUP_PIXELS


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Y41pError("input must be bytes")
    buf = bytes(data)
    total = len(buf)

    # ---- container header -------------------------------------------------
    if total < HEADER_SIZE or buf[:4] != MAGIC:
        raise Y41pError("missing Y41P container header")
    width, height, num_frames, reserved = struct.unpack_from("<HHHH", buf, 4)
    if width == 0 or height == 0:
        raise Y41pError("invalid dimensions")
    if reserved != 0:
        raise Y41pError("non-zero reserved field")

    aligned_width = _align8(width)
    groups_per_row = aligned_width // GROUP_PIXELS
    row_stride = groups_per_row * GROUP_SIZE
    if row_stride < GROUP_SIZE:
        # Width is >= 1 so this is defensive; a row always needs a full group.
        raise Y41pError("row stride smaller than one 12-byte macro group")
    chroma_width = (width + CHROMA_RATIO - 1) // CHROMA_RATIO
    frame_payload_size = row_stride * height

    # ---- frame payloads ---------------------------------------------------
    pos = HEADER_SIZE
    all_y, all_u, all_v = bytearray(), bytearray(), bytearray()
    first_y = []

    for frame_idx in range(num_frames):
        if total - pos < FRAME_HDR_SIZE:
            raise Y41pError("truncated frame header at frame %d" % frame_idx)
        fsize = struct.unpack_from("<I", buf, pos)[0]
        pos += FRAME_HDR_SIZE

        # Exact boundary check: a frame is height bottom-up rows of
        # row_stride bytes; anything shorter is truncated, anything longer
        # carries dirty padding that would desync the stream.
        if fsize < frame_payload_size:
            raise Y41pError(
                "frame %d payload is %d bytes, minimum is %d"
                % (frame_idx, fsize, frame_payload_size))
        if fsize > frame_payload_size:
            raise Y41pError(
                "frame %d payload is %d bytes, expected %d"
                % (frame_idx, fsize, frame_payload_size))
        if total - pos < fsize:
            raise Y41pError("truncated frame payload at frame %d" % frame_idx)
        pkt = buf[pos:pos + fsize]
        pos += fsize

        fy = bytearray(width * height)
        fu = bytearray(chroma_width * height)
        fv = bytearray(chroma_width * height)
        off = 0

        # Bt848 encodes scan lines bottom-up: the first stored row is the
        # bottom line (height-1), the last one is the top line (0).
        for src_row in range(height):
            dst_row = height - 1 - src_row
            y_row = dst_row * width
            c_row = dst_row * chroma_width
            for g in range(groups_per_row):
                b = pkt[off:off + GROUP_SIZE]
                off += GROUP_SIZE
                col = g * GROUP_PIXELS

                # Luma: b[0:4] = Y0..Y3, b[6:10] = Y4..Y7; crop padding.
                n_y = min(GROUP_PIXELS, width - col)
                if n_y > 0:
                    head = min(4, n_y)
                    fy[y_row + col:y_row + col + head] = b[0:head]
                    if n_y > 4:
                        tail = n_y - 4
                        fy[y_row + col + 4:y_row + col + n_y] = b[6:6 + tail]

                # Chroma: b[4]/b[5] = U0/V0, b[10]/b[11] = U1/V1.
                c0 = 2 * g
                if c0 < chroma_width:
                    fu[c_row + c0] = b[4]
                    fv[c_row + c0] = b[5]
                if c0 + 1 < chroma_width:
                    fu[c_row + c0 + 1] = b[10]
                    fv[c_row + c0 + 1] = b[11]

        if frame_idx == 0:
            first_y = list(fy[:min(8, width)])
        all_y.extend(fy)
        all_u.extend(fu)
        all_v.extend(fv)

    if pos != total:
        raise Y41pError("trailing bytes after last frame")

    planes = bytes(all_y) + bytes(all_u) + bytes(all_v)
    return {
        "width": width,
        "height": height,
        "aligned_width": aligned_width,
        "chroma_width": chroma_width,
        "frames": num_frames,
        "first_y": first_y,
        "y_crc32": "%08x" % (zlib.crc32(all_y) & 0xFFFFFFFF),
        "u_crc32": "%08x" % (zlib.crc32(all_u) & 0xFFFFFFFF),
        "v_crc32": "%08x" % (zlib.crc32(all_v) & 0xFFFFFFFF),
        "crc32": "%08x" % (zlib.crc32(planes) & 0xFFFFFFFF),
    }
