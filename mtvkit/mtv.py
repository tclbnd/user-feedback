"""Portable MP4 player MTV (.mtv) container demuxer."""
import struct
import zlib


class MtvError(ValueError):
    pass


HEADER_SIZE = 512
# Each audio subsegment is one fixed-size 256-byte MP3 block.
AUDIO_BLOCK_SIZE = 256


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MtvError("input must be bytes")
    buf = bytes(data)
    if len(buf) < HEADER_SIZE or buf[0:3] not in (b"AMV", b"MTV"):
        raise MtvError("invalid MTV header")
    if buf[43:46] != b"MP3":
        raise MtvError("invalid MTV audio id")

    file_size, declared_segments = struct.unpack_from("<II", buf, 3)
    audio_br = struct.unpack_from("<H", buf, 46)[0]
    bpp = buf[51]
    width, height, img_seg_size = struct.unpack_from("<HHH", buf, 52)
    audio_subsegments = struct.unpack_from("<H", buf, 62)[0]
    if bpp == 0 or height == 0 or img_seg_size == 0 or audio_subsegments == 0:
        raise MtvError("invalid MTV dimensions or audio subsegments")

    # Width is optional: when absent it is inferred from the frame payload size.
    if width == 0:
        inferred = (img_seg_size * 8) // bpp // height
        if inferred == 0 or inferred * height * bpp // 8 != img_seg_size:
            raise MtvError("invalid MTV dimensions or audio subsegments")
        width = inferred

    pixel_bytes = width * height * bpp // 8
    if pixel_bytes != img_seg_size:
        raise MtvError("invalid MTV dimensions or audio subsegments")

    # Each frame carries `audio_subsegments` blocks of audio; 8 kbps of stream
    # budget per block yields the integer frame rate.
    video_fps = audio_br // (8 * audio_subsegments)
    if video_fps == 0:
        raise MtvError("invalid MTV dimensions or audio subsegments")

    full_seg = audio_subsegments * AUDIO_BLOCK_SIZE + img_seg_size
    pos = HEADER_SIZE
    audio_buf = bytearray()
    video_buf = bytearray()
    first_pixel_rgb = []
    video_frames = 0
    audio_chunks = 0

    # All declared segments must be fully present; a residual partial segment
    # past the final complete one (e.g. a trailing capture fragment) is ignored.
    if len(buf) - pos < declared_segments * full_seg:
        raise MtvError("truncated MTV segment")

    while pos + full_seg <= len(buf):
        for _ in range(audio_subsegments):
            audio_buf.extend(buf[pos : pos + AUDIO_BLOCK_SIZE])
            audio_chunks += 1
            pos += AUDIO_BLOCK_SIZE
        raw_frame = buf[pos : pos + img_seg_size]
        pos += img_seg_size
        frame_rgb = bytearray()
        for i in range(0, pixel_bytes, 2):
            px = struct.unpack_from("<H", raw_frame, i)[0]
            r5 = (px >> 11) & 0x1F
            g6 = (px >> 5) & 0x3F
            b5 = px & 0x1F
            frame_rgb.extend(((r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)))
        if not first_pixel_rgb and len(frame_rgb) >= 3:
            first_pixel_rgb = [frame_rgb[0], frame_rgb[1], frame_rgb[2]]
        video_buf.extend(frame_rgb)
        video_frames += 1

    return {
        "file_size": file_size,
        "declared_segments": declared_segments,
        "width": width,
        "height": height,
        "bpp": bpp,
        "audio_bitrate_kbps": audio_br,
        "audio_subsegments": audio_subsegments,
        "video_fps": video_fps,
        "frames": video_frames,
        "audio_chunks": audio_chunks,
        "audio_bytes": len(audio_buf),
        "first_pixel_rgb": first_pixel_rgb,
        "audio_crc32": f"{zlib.crc32(bytes(audio_buf)) & 0xFFFFFFFF:08x}",
        "video_crc32": f"{zlib.crc32(bytes(video_buf)) & 0xFFFFFFFF:08x}",
    }
