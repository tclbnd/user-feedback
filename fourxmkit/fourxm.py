"""4X Technologies (``.4xm``) RIFF multimedia container demuxer.

The container is a little-endian RIFF file with a ``4XMV`` form type::

    RIFF<size>4XMV
      LIST<size>HEAD
        std_<8>                # frame rate: u32 reserved + f32 fps
        LIST<size>TRK_
          vtrk<68>             # video track header (version @+8, w @+28, h @+32)
        LIST<size>TRK_
          strk<40>             # audio track header (id @+0, codec @+4,
                               #   channels @+28, rate @+32, bits @+36)
        ... more track headers (nested LIST/TRK_ allowed)
      LIST<size>MOVI
        LIST<size>FRM_
          ifrm/pfrm/cfrm/ifr2/pfr2/cfr2<size>  # video chunks
          snd_<size>  u32 track_id u32 data_len <audio bytes>
        ... more FRM_ groups / packets

Only the structural information needed by the ``parse`` output contract is
extracted; payloads are treated as opaque bytes (CRC-32 is computed over the
demuxed payloads).
"""
import struct
import zlib

__all__ = ["FourxmError", "parse"]


class FourxmError(ValueError):
    """Raised when a ``.4xm`` blob is malformed or violates the container contract."""


# Video chunk FourCCs recognised inside MOVI (the two generations of 4XM frames).
VIDEO_TAGS = (b"ifrm", b"pfrm", b"cfrm", b"ifr2", b"pfr2", b"cfr2")
VIDEO_TAG_SET = frozenset(VIDEO_TAGS)

# strk codec selector values (see the 4XM container specification / FFmpeg).
CODEC_ADPCM_4XM = 1
CODEC_PCM = 0

# Fixed field offsets inside the fixed-size track header bodies.
VTRK_VERSION_OFF = 8
VTRK_WIDTH_OFF = 28
VTRK_HEIGHT_OFF = 32
VTRK_MIN_SIZE = 36  # enough to read version/width/height (through offset 36)

STRK_ID_OFF = 0
STRK_CODEC_OFF = 4
STRK_CHANNELS_OFF = 28
STRK_RATE_OFF = 32
STRK_BITS_OFF = 36
STRK_MIN_SIZE = 40


def _u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _f32(buf: bytes, off: int) -> float:
    return struct.unpack_from("<f", buf, off)[0]


def _iter_chunks(buf: bytes, start: int, end: int):
    """Yield ``(tag, body_offset, size, payload_end)`` for RIFF chunks in ``[start, end)``.

    Every declared chunk is bounds-checked against the enclosing region and the
    whole buffer.  RIFF word alignment (an extra pad byte when ``size`` is odd)
    is honoured when advancing to the next sibling chunk.
    """
    n = len(buf)
    o = start
    while o + 8 <= end:
        tag = buf[o:o + 4]
        size = _u32(buf, o + 4)
        body = o + 8
        payload_end = body + size
        if payload_end > end or payload_end > n:
            raise FourxmError(
                "truncated %r chunk at offset %#x: size %d runs past container"
                % (tag.decode("latin1", "replace"), o, size)
            )
        yield tag, body, size, payload_end
        o = payload_end + (size & 1)
        if o > end:
            raise FourxmError(
                "padding byte of chunk at offset %#x overruns container" % o
            )
    if o != end:
        raise FourxmError("truncated chunk header at offset %#x" % o)


def _parse_vtrk(buf: bytes, body: int, size: int) -> dict:
    if size < VTRK_MIN_SIZE:
        raise FourxmError("truncated vtrk video track header (%d bytes)" % size)
    version = _u32(buf, body + VTRK_VERSION_OFF)
    width = _u32(buf, body + VTRK_WIDTH_OFF)
    height = _u32(buf, body + VTRK_HEIGHT_OFF)
    return {"version": version, "width": width, "height": height}


def _codec_name(codec_raw: int, bits: int) -> str:
    if codec_raw == CODEC_ADPCM_4XM:
        return "adpcm_4xm"
    if codec_raw == CODEC_PCM:
        if bits == 8:
            return "pcm_u8"
        if bits == 16:
            return "pcm_s16le"
        raise FourxmError(
            "invalid PCM audio bit depth %d in strk track header" % bits
        )
    raise FourxmError("unsupported audio codec selector %d in strk" % codec_raw)


def _parse_strk(buf: bytes, body: int, size: int) -> dict:
    if size < STRK_MIN_SIZE:
        raise FourxmError("truncated strk audio track header (%d bytes)" % size)
    track_id = _u32(buf, body + STRK_ID_OFF)
    codec_raw = _u32(buf, body + STRK_CODEC_OFF)
    channels = _u32(buf, body + STRK_CHANNELS_OFF)
    sample_rate = _u32(buf, body + STRK_RATE_OFF)
    bits = _u32(buf, body + STRK_BITS_OFF)
    if channels == 0:
        raise FourxmError("invalid audio track parameter: channels=0 (track %d)" % track_id)
    if sample_rate == 0:
        raise FourxmError("invalid audio track parameter: sample_rate=0 (track %d)" % track_id)
    if bits == 0:
        raise FourxmError("invalid audio track parameter: bits=0 (track %d)" % track_id)
    codec = _codec_name(codec_raw, bits)
    return {
        "track_id": track_id,
        "codec": codec,
        "channels": channels,
        "sample_rate": sample_rate,
        "bits": bits,
    }


def _scan_head(buf: bytes, start: int, end: int, state: dict) -> None:
    """Recursively scan LIST/HEAD (and nested TRK_ lists) for std_/vtrk/strk."""
    for tag, body, size, _payload_end in _iter_chunks(buf, start, end):
        if tag == b"LIST":
            # LIST payload begins with the 4-byte list type; children follow.
            _scan_head(buf, body + 4, body + size, state)
            continue
        if tag == b"std_":
            # Layout used by 4XM files: u32 reserved/zero followed by the
            # frame rate as a little-endian IEEE-754 float.
            if size < 8:
                raise FourxmError("truncated std_ frame-rate chunk (%d bytes)" % size)
            fps = round(_f32(buf, body + 4), 4)
            if not (fps > 0) or fps != fps:  # reject <=0 and NaN
                raise FourxmError("invalid frame rate in std_ chunk: %r" % fps)
            state["fps"] = fps
        elif tag == b"vtrk":
            if state["video"] is not None:
                raise FourxmError("duplicate vtrk video track header")
            state["video"] = _parse_vtrk(buf, body, size)
        elif tag == b"strk":
            track = _parse_strk(buf, body, size)
            tid = track["track_id"]
            if tid in state["audio"]:
                raise FourxmError("duplicate audio track id %d" % tid)
            state["audio"][tid] = track


def _scan_movi(buf: bytes, start: int, end: int, state: dict) -> None:
    """Recursively scan LIST/MOVI (and nested FRM_ lists) for media packets."""
    for tag, body, size, _payload_end in _iter_chunks(buf, start, end):
        if tag == b"LIST":
            _scan_movi(buf, body + 4, body + size, state)
            continue
        if tag in VIDEO_TAG_SET:
            payload = buf[body:body + size]
            state["video_pts"].append(len(state["video_pts"]))
            name = tag.decode("ascii")
            state["video_tag_counts"][name] = (
                state["video_tag_counts"].get(name, 0) + 1
            )
            state["video_crc"] = zlib.crc32(payload, state["video_crc"])
        elif tag == b"snd_":
            # snd_ payload: u32 track_id, u32 data_len, then data_len bytes.
            if size < 8:
                raise FourxmError("truncated snd_ audio packet (%d bytes)" % size)
            track_id = _u32(buf, body)
            data_len = _u32(buf, body + 4)
            if 8 + data_len > size:
                raise FourxmError(
                    "snd_ packet track %d declares %d audio bytes but chunk holds %d"
                    % (track_id, data_len, size - 8)
                )
            data = buf[body + 8:body + 8 + data_len]
            state["audio_packets"].append((track_id, data))


def parse(data: bytes) -> dict:
    """Demux a complete ``.4xm`` byte string into the fourxmkit output dict.

    Raises :class:`FourxmError` on any framing or parameter violation.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise FourxmError("input must be bytes")
    buf = bytes(data)

    # --- Outer RIFF / 4XMV signature -------------------------------------
    if len(buf) < 12 or buf[0:4] != b"RIFF" or buf[8:12] != b"4XMV":
        raise FourxmError("invalid 4XM RIFF header (expected RIFF....4XMV)")
    riff_size = _u32(buf, 4)
    riff_end = 8 + riff_size
    if riff_end > len(buf):
        raise FourxmError(
            "RIFF declared size %d (end %d) exceeds file length %d (truncated)"
            % (riff_size, riff_end, len(buf))
        )
    # The canonical opening is RIFF -> LIST/HEAD at fixed offsets.
    if (
        len(buf) < 24
        or buf[12:16] != b"LIST"
        or buf[20:24] != b"HEAD"
    ):
        raise FourxmError("missing LIST/HEAD header")

    head_state = {"fps": 1.0, "video": None, "audio": {}}
    movi_state = {
        "video_pts": [],
        "video_tag_counts": {},
        "video_crc": 0,
        "audio_packets": [],
    }

    # --- Walk the top-level RIFF chunks (HEAD and MOVI LISTs) -------------
    saw_head = False
    for tag, body, size, _payload_end in _iter_chunks(buf, 12, riff_end):
        if tag != b"LIST" or size < 4:
            # Unknown top-level chunk (or a malformed LIST); skip opaque data.
            continue
        list_type = buf[body:body + 4]
        children_start = body + 4
        children_end = body + size
        if list_type == b"HEAD":
            saw_head = True
            _scan_head(buf, children_start, children_end, head_state)
        elif list_type == b"MOVI":
            _scan_movi(buf, children_start, children_end, movi_state)

    if not saw_head:
        raise FourxmError("no LIST/HEAD chunk found in RIFF container")

    video = head_state["video"]
    video_pts = movi_state["video_pts"]

    # A MOVI full of video frames without a vtrk declaration is unusable.
    if video is None and video_pts:
        raise FourxmError("video chunks present but no vtrk track header")

    # --- Aggregate audio packets onto the declared strk tracks ------------
    # Accumulators keyed by declared track id (packets referencing an
    # undeclared id are structurally valid but cannot be summarised and are
    # ignored, matching the tolerant behaviour expected of the demuxer).
    audio_acc = {
        tid: {
            "track_id": tr["track_id"],
            "codec": tr["codec"],
            "channels": tr["channels"],
            "sample_rate": tr["sample_rate"],
            "bits": tr["bits"],
            "packets": 0,
            "total_samples": 0,
            "audio_pts_list": [],
            "_crc": 0,
        }
        for tid, tr in head_state["audio"].items()
    }

    for track_id, payload in movi_state["audio_packets"]:
        acc = audio_acc.get(track_id)
        if acc is None:
            continue
        # Sample-frame count for the packet: convert payload bits using the
        # declared per-sample bit depth and channel count.  Works for 4-bit
        # ADPCM as well as 8/16-bit PCM (never divides by zero).
        frame_count = (len(payload) * 8) // (acc["bits"] * acc["channels"])
        acc["audio_pts_list"].append(acc["total_samples"])
        acc["total_samples"] += frame_count
        acc["packets"] += 1
        acc["_crc"] = zlib.crc32(payload, acc["_crc"])

    audio_tracks = []
    for tid in sorted(audio_acc):
        acc = audio_acc[tid]
        audio_tracks.append({
            "track_id": acc["track_id"],
            "codec": acc["codec"],
            "channels": acc["channels"],
            "sample_rate": acc["sample_rate"],
            "bits": acc["bits"],
            "packets": acc["packets"],
            "total_samples": acc["total_samples"],
            "audio_pts_list": acc["audio_pts_list"],
            "crc32": "%08x" % (acc["_crc"] & 0xFFFFFFFF),
        })

    return {
        "width": video["width"] if video is not None else 0,
        "height": video["height"] if video is not None else 0,
        "video_version": video["version"] if video is not None else 0,
        "fps": head_state["fps"],
        "frames": len(video_pts),
        "video_pts_list": video_pts,
        "video_tag_counts": movi_state["video_tag_counts"],
        "video_crc32": "%08x" % (movi_state["video_crc"] & 0xFFFFFFFF),
        "audio_tracks": audio_tracks,
    }
