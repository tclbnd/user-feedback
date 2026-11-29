"""Adobe Flash Screen Video v1 (FLASHSV) tiled zlib screen codec decoder.

A ``.fsv1`` file wraps one or more raw Flash Screen Video v1 packets:

* 8-byte little-endian container header: magic ``b"FSV1"``, a reserved
  ``uint16`` and the ``uint16`` packet count.
* For every packet: a little-endian ``uint32`` payload length followed by the
  raw packet bytes.  A 0-byte payload is an empty packet that emits no frame.

Each non-empty packet starts with a 4-byte big-endian frame header (per the
SWF "Screen Video V1 Packet" / FFmpeg ``flashsv`` specification) whose nibbles
encode the block and image dimensions::

    BlockWidthCode  : 4 bits   -> block width  = (code + 1) * 16
    BlockHeightCode : 4 bits   -> block height = (code + 1) * 16
    ImageWidth      : 12 bits  (bits 15..4 of the 32-bit word)
    ImageHeight     : 12 bits  (bits 3..0 high nibble then low byte)

The header is followed by zlib-compressed BGR24 tiles walked left-to-right,
top-to-bottom.  Every tile is prefixed by a big-endian ``uint16`` length:

* length 0  -> the tile is unchanged from the previous frame (skip);
* length >0 -> that many bytes of zlib data decompress to a tightly packed
  BGR24 rectangle whose rows run left-to-right.

A packet only carries the leading run of tiles it touches, so tiles are read
until the packet bytes are exhausted.  Interior tiles always fill a whole
block; edge tiles may be either full blocks that need cropping to the visible
canvas or tightly cropped rectangles already trimmed to the frame border.
"""
import struct
import zlib

CONTAINER_MAGIC = b"FSV1"
CONTAINER_HEADER = struct.Struct("<4sHH")
PACKET_LENGTH = struct.Struct("<I")
BLOCK_LENGTH = struct.Struct(">H")


class FlashsvError(ValueError):
    """Raised when a FLASHSV stream is malformed or cannot be decoded."""


def _frame_header(pkt: bytes):
    """Decode the 4-byte big-endian Screen Video v1 frame header."""
    b0, b1, b2, b3 = pkt[:4]
    block_w = ((b0 >> 4) + 1) * 16
    block_h = ((b0 & 0x0F) + 1) * 16
    image_w = (b1 << 4) | (b2 >> 4)
    image_h = ((b2 & 0x0F) << 8) | b3
    return block_w, block_h, image_w, image_h


def _tile_geometry(raw_len, block_w, block_h, vis_w, vis_h, tile_idx):
    """Resolve the (pixel width, pixel height) of one decompressed tile.

    Tiles normally decode to a full ``block_w * block_h`` BGR24 block whose
    visible region is cropped when blitting.  They may instead decode to a
    smaller tightly packed rectangle (partial tiles, including frame-border
    crops), in which case every factor pair fitting the visible region is a
    candidate.  Widths spanning the whole visible row and heights spanning the
    whole visible column are preferred, then the most square-like shape.
    """
    if raw_len % 3:
        raise FlashsvError(
            "tile %d: decompressed %d bytes is not a whole BGR24 pixel count"
            % (tile_idx, raw_len)
        )
    pixels = raw_len // 3
    if pixels == 0 or pixels > block_w * block_h:
        raise FlashsvError(
            "tile %d: %d pixels outside block capacity %dx%d"
            % (tile_idx, pixels, block_w, block_h)
        )

    if pixels == block_w * block_h:
        return block_w, block_h

    candidates = [
        (w, pixels // w)
        for w in range(1, min(vis_w, pixels) + 1)
        if pixels % w == 0 and pixels // w <= vis_h
    ]
    if not candidates:
        raise FlashsvError(
            "tile %d: cannot fit %d decompressed pixels into visible tile "
            "%dx%d of block %dx%d"
            % (tile_idx, pixels, vis_w, vis_h, block_w, block_h)
        )

    def rank(wh):
        w, h = wh
        return (
            w != vis_w,          # prefer rows spanning the visible width
            h != vis_h,          # then columns spanning the visible height
            abs(w - h),          # then the most square-like rectangle
            w,
        )

    return min(candidates, key=rank)


def parse(data: bytes) -> dict:
    """Decode a FLASHSV container and return frame statistics and checksums."""
    if not isinstance(data, (bytes, bytearray)):
        raise FlashsvError("input must be bytes")
    buf = bytes(data)

    if len(buf) < CONTAINER_HEADER.size:
        raise FlashsvError("missing FSV1 container header")
    magic, reserved, num_packets = CONTAINER_HEADER.unpack_from(buf, 0)
    if magic != CONTAINER_MAGIC:
        raise FlashsvError("missing FSV1 container header")
    if reserved != 0:
        raise FlashsvError("reserved container field must be zero, got %d" % reserved)

    width = height = 0
    canvas = bytearray()
    frame_crcs = []
    block_sizes = []
    updated_blocks = 0
    skipped_blocks = 0
    running_crc = 0

    offset = CONTAINER_HEADER.size
    for _ in range(num_packets):
        if offset + PACKET_LENGTH.size > len(buf):
            raise FlashsvError("truncated packet length prefix")
        (pkt_len,) = PACKET_LENGTH.unpack_from(buf, offset)
        offset += PACKET_LENGTH.size
        if offset + pkt_len > len(buf):
            raise FlashsvError("truncated packet payload")
        pkt = buf[offset:offset + pkt_len]
        offset += pkt_len

        # A 0-byte packet carries no frame and leaves the canvas untouched.
        if pkt_len == 0:
            continue
        if pkt_len < 4:
            raise FlashsvError("packet shorter than 4-byte frame header")

        block_w, block_h, image_w, image_h = _frame_header(pkt)
        if image_w == 0 or image_h == 0:
            raise FlashsvError("frame dimensions must be non-zero")

        if width == 0:
            width, height = image_w, image_h
            canvas = bytearray(width * height * 3)
        elif (image_w, image_h) != (width, height):
            raise FlashsvError(
                "frame dimension changed from %dx%d to %dx%d"
                % (width, height, image_w, image_h)
            )

        if block_w > width or block_h > height:
            raise FlashsvError(
                "block size %dx%d exceeds frame %dx%d"
                % (block_w, block_h, width, height)
            )

        blocks_per_row = (width + block_w - 1) // block_w
        blocks_per_col = (height + block_h - 1) // block_h
        total_tiles = blocks_per_row * blocks_per_col
        block_sizes.append([block_w, block_h])

        pos = 4
        tile_idx = 0
        while pos < pkt_len:
            if pos + BLOCK_LENGTH.size > pkt_len:
                raise FlashsvError("truncated block length prefix")
            (block_len,) = BLOCK_LENGTH.unpack_from(pkt, pos)
            pos += BLOCK_LENGTH.size

            if tile_idx >= total_tiles:
                raise FlashsvError(
                    "more tile entries than the %dx%d grid allows"
                    % (blocks_per_row, blocks_per_col)
                )

            tile_x = (tile_idx % blocks_per_row) * block_w
            tile_y = (tile_idx // blocks_per_row) * block_h
            vis_w = min(block_w, width - tile_x)
            vis_h = min(block_h, height - tile_y)
            tile_idx += 1

            if block_len == 0:
                # Inter-frame unchanged tile: keep the previous pixels.
                skipped_blocks += 1
                continue
            if pos + block_len > pkt_len:
                raise FlashsvError("truncated zlib block payload")

            try:
                raw = zlib.decompress(pkt[pos:pos + block_len])
            except zlib.error as exc:
                raise FlashsvError("corrupt zlib stream: %s" % exc) from exc
            pos += block_len

            tile_w, tile_h = _tile_geometry(
                len(raw), block_w, block_h, vis_w, vis_h, tile_idx - 1
            )
            # Full blocks can extend past the frame border; only the visible
            # rows and columns are blitted.
            copy_w = min(tile_w, vis_w)
            copy_h = min(tile_h, vis_h)

            updated_blocks += 1
            for row in range(copy_h):
                src = row * tile_w * 3
                dst = ((tile_y + row) * width + tile_x) * 3
                canvas[dst:dst + copy_w * 3] = raw[src:src + copy_w * 3]

        frame_crc = zlib.crc32(canvas) & 0xFFFFFFFF
        frame_crcs.append("%08x" % frame_crc)
        running_crc = zlib.crc32(canvas, running_crc) & 0xFFFFFFFF

    return {
        "width": width,
        "height": height,
        "frames": len(frame_crcs),
        "block_sizes": block_sizes,
        "updated_blocks": updated_blocks,
        "skipped_blocks": skipped_blocks,
        "first_pixel_bgr": list(canvas[:3]) if frame_crcs else [],
        "frame_crcs": frame_crcs,
        "crc32": "%08x" % running_crc,
    }
