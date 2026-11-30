"""TechnoTrend MPEG-2 PVA (``.pva``) DVB broadcast demuxer.

A PVA stream is a sequence of 8-byte fixed headers followed by a variable
length payload::

    offset  size  field
    ------  ----  -----------------------------------------------------------
    0       2     syncword ``AV`` (0x41 0x56)
    2       1     stream id (1 = video, 2 = audio)
    3       1     8-bit packet counter (per stream, wraps modulo 256)
    4       1     reserved, always 0x55 in well formed recordings
    5       1     flags
    6       2     payload length (big endian, bytes following the header)

Video payload (stream id 1)
---------------------------
When ``PVA_VIDEO_PTS`` (0x10) is set in the flags byte the payload starts
with a 32-bit, big endian presentation timestamp on the MPEG 90 kHz clock.
The lower nibble of the flags byte carries the number of bytes the demuxer
has to discard around the embedded MPEG start code:

* bits 3..2 -> ``pre_bytes`` (stuffing before the start code)
* bits 1..0 -> ``post_bytes`` (stuffing after the start code)

Audio payload (stream id 2)
---------------------------
Audio packets carry an embedded MPEG-2 PES stream.  A new PES packet begins
with the ``00 00 01`` start code prefix followed by a PES stream id
(``0xC0``..``0xDF``); its header may contain a 33-bit PTS encoded in the
classic five "marker bit" bytes.  Subsequent PVA packets that do not start
with the prefix continue the same PES packet (``continue_pes``); the
continuation state is kept per audio stream, so video packets interleaved
between two audio fragments do not disturb it.  A packet that *should*
start a PES but whose prefix is damaged is skipped and the demuxer
re-synchronises at the next valid start code instead of aborting.

Any byte that is not part of a valid PVA packet (leading garbage, bytes left
behind by a corrupted packet, ...) is skipped one byte at a time while the
scanner hunts for the next ``AV`` syncword and counted in ``resync_bytes``.
"""
import struct
import zlib

PVA_MAGIC = b"AV"
PVA_RESERVED = 0x55
PVA_HEADER_SIZE = 8

STREAM_VIDEO = 1
STREAM_AUDIO = 2

# flags byte bits -----------------------------------------------------------
PVA_VIDEO_PTS = 0x10        # video payload carries a 32-bit 90 kHz PTS prefix
PVA_VIDEO_PRE_MASK = 0x0C   # bits 3..2: pre start-code bytes
PVA_VIDEO_POST_MASK = 0x03  # bits 1..0: post start-code bytes
PVA_VIDEO_PRE_SHIFT = 2

PES_START_PREFIX = b"\x00\x00\x01"
PES_MIN_HEADER_SIZE = 9     # prefix(3) + sid(1) + length(2) + flags(2) + len(1)
PES_MPEG2_MARKER = 0x80     # PES header flags[0] for an MPEG-2 PES packet
PTS_FREQ_HZ = 90000


class PvaError(ValueError):
    """Raised when the input cannot be interpreted as a PVA stream at all."""


def _decode_pes_pts(stamp):
    """Decode the five marker-bit bytes of an MPEG-2 PTS/DTS field.

    Layout (MSB first)::

        0010 pts32..30 1 | pts29..22 | pts21..15 1 | pts14..7 | pts6..0 1
    """
    return (
        ((stamp[0] >> 1) & 0x07) << 30
        | stamp[1] << 22
        | ((stamp[2] >> 1) & 0x7F) << 15
        | stamp[3] << 7
        | ((stamp[4] >> 1) & 0x7F)
    )


def _crc32_hex(buf):
    return "%08x" % (zlib.crc32(buf) & 0xFFFFFFFF)


def _track_stream(buffers, order, sid, chunk):
    if sid not in buffers:
        buffers[sid] = bytearray()
        order.append(sid)
    buffers[sid].extend(chunk)


def _parse_audio_pes(payload, state):
    """Split one audio PVA payload into PES header info and ES bytes.

    ``state`` is the per-stream mutable dictionary holding the continuation
    bookkeeping.  Returns ``(info, es_bytes)`` where ``info`` contains the
    keys merged into the per-packet result dict.

    PVA audio never carries an explicit "PES finished" marker (broadcast
    recorders routinely write ``pes_length = 0`` for unbounded PES packets),
    so PES boundaries are inferred from two signals.  A payload beginning
    with ``00 00 01 / 0xC0..0xDF`` always opens a new PES.  Otherwise the
    per-stream PVA packet counter decides: an incrementing counter means the
    fragment continues the current PES, while a discontinuity (counter reset
    or a dropped packet) means a fresh PES start was expected -- and a
    missing/damaged start code there is a recoverable error.  The declared
    PES length is only used to trim ES bytes when a fragment is larger than
    the announced PES.
    """
    starts_pes = (
        len(payload) >= 4
        and payload[:3] == PES_START_PREFIX
        and 0xC0 <= payload[3] <= 0xDF
    )

    if state["in_pes"] and starts_pes:
        # A new start code terminates the previous PES.
        state["in_pes"] = False

    expect_start = not state["in_pes"]
    if state["in_pes"] and state["last_counter"] is not None:
        if state["counter"] != (state["last_counter"] + 1) & 0xFF:
            # Counter discontinuity: the previous PES is gone and a new one
            # should start in this packet.
            state["in_pes"] = False
            expect_start = True

    if expect_start:
        # A new PES packet is mandatory here.  A damaged start code must not
        # kill the whole demux: drop this packet and keep scanning for the
        # next valid PES start code.
        if not starts_pes or len(payload) < PES_MIN_HEADER_SIZE:
            state["recovered"] = True
            state["last_counter"] = state["counter"]
            return {
                "pts": None,
                "pes_sid": state["pes_sid"],
                "continue_pes": False,
                "recovered": True,
            }, b""

        pes_sid = payload[3]
        pes_length = struct.unpack_from(">H", payload, 4)[0]
        pes_flags1 = payload[6]
        pes_flags2 = payload[7]
        header_data_len = payload[8]

        pts = None
        header_size = PES_MIN_HEADER_SIZE
        if (pes_flags1 & 0xC0) == 0x80 and pes_flags2 == PES_MPEG2_MARKER:
            # MPEG-2 PES packet carrying a PTS (the PTS-only indicator is
            # 0x80; the DTS variant 0xC0 is never produced for PVA audio).
            if header_data_len >= 5 and len(payload) >= header_size + 5:
                pts = _decode_pes_pts(payload[header_size:header_size + 5])
        header_size += header_data_len
        if header_size > len(payload):
            state["recovered"] = True
            state["last_counter"] = state["counter"]
            return {
                "pts": None,
                "pes_sid": pes_sid,
                "continue_pes": False,
                "recovered": True,
            }, b""

        # ES bytes promised by the PES length field.  packet_length counts
        # the two flag bytes, the header-data-length byte, the optional
        # header data and the ES bytes; a zero value means "unbounded".
        state["in_pes"] = True
        state["pes_sid"] = pes_sid
        state["pts"] = pts
        state["remaining"] = (
            pes_length - 3 - header_data_len if pes_length else None
        )

        es = payload[header_size:]
        info = {"pts": pts, "pes_sid": pes_sid,
                "continue_pes": False, "recovered": False}
    else:
        es = payload
        info = {"pts": state["pts"], "pes_sid": state["pes_sid"],
                "continue_pes": True, "recovered": False}

    remaining = state["remaining"]
    if remaining is not None and len(es) > remaining > 0:
        # This fragment physically overflows the announced PES length: keep
        # only the bytes belonging to the current PES.  A short or exact
        # continuation fragment is always taken verbatim, because real PVA
        # recordings routinely announce more ES than they deliver.
        es = es[:remaining]
        state["remaining"] = 0

    state["last_counter"] = state["counter"]
    return info, es


def parse(data):
    """Demux a TechnoTrend PVA byte string.

    Returns a dictionary with stream summaries, timing information and one
    entry per demuxed PVA packet.  Raises :class:`PvaError` only when no PVA
    packet can be found at all; corrupted packets and garbage bytes are
    handled by re-synchronisation instead.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise PvaError("PVA input must be bytes-like")
    data = bytes(data)
    if len(data) < PVA_HEADER_SIZE:
        raise PvaError("truncated PVA stream")

    pos = 0
    total = len(data)
    resync_bytes = 0
    packets = []

    # Elementary stream bytes, keyed by stream id, for the crc/byte summary.
    es_buffers = {}
    stream_order = []
    # Per audio-stream PES continuation state.
    audio_state = {}
    timestamps = []

    while pos < total:
        if data[pos:pos + 2] != PVA_MAGIC:
            pos += 1
            resync_bytes += 1
            continue

        if pos + PVA_HEADER_SIZE > total:
            # Stray header at end of file: count the trailing bytes as
            # resync garbage rather than dying on an incomplete header.
            resync_bytes += total - pos
            break

        sid = data[pos + 2]
        counter = data[pos + 3]
        reserved = data[pos + 4]
        flags = data[pos + 5]
        length = struct.unpack_from(">H", data, pos + 6)[0]
        payload_start = pos + PVA_HEADER_SIZE
        payload_end = payload_start + length

        if sid not in (STREAM_VIDEO, STREAM_AUDIO) or reserved != PVA_RESERVED:
            # Looks like an "AV" coincidence inside garbage: resync.
            pos += 1
            resync_bytes += 1
            continue

        if payload_end > total:
            raise PvaError("truncated PVA packet at offset %d" % pos)

        payload = data[payload_start:payload_end]
        pos = payload_end

        if sid == STREAM_VIDEO:
            pts = None
            pre_bytes = (flags & PVA_VIDEO_PRE_MASK) >> PVA_VIDEO_PRE_SHIFT
            post_bytes = flags & PVA_VIDEO_POST_MASK
            es = payload
            if flags & PVA_VIDEO_PTS:
                if len(payload) < 4:
                    raise PvaError("video packet missing 32-bit PTS")
                pts = struct.unpack_from(">I", payload, 0)[0]
                es = payload[4:]
                timestamps.append(pts)

            _track_stream(es_buffers, stream_order, STREAM_VIDEO, es)
            packets.append({
                "stream": "video",
                "counter": counter,
                "pts": pts,
                "pre_bytes": pre_bytes,
                "post_bytes": post_bytes,
                "size": len(es),
                "crc32": _crc32_hex(es),
            })
        else:
            state = audio_state.get(sid)
            if state is None:
                state = {
                    "in_pes": False,
                    "pes_sid": None,
                    "pts": None,
                    "remaining": None,
                    "recovered": False,
                    "counter": counter,
                    "last_counter": None,
                }
                audio_state[sid] = state
            state["counter"] = counter

            info, es = _parse_audio_pes(payload, state)
            _track_stream(es_buffers, stream_order, STREAM_AUDIO, es)
            packets.append({
                "stream": "audio",
                "counter": counter,
                "pts": info["pts"],
                "pes_sid": info["pes_sid"],
                "continue_pes": info["continue_pes"],
                "recovered": info["recovered"],
                "size": len(es),
                "crc32": _crc32_hex(es),
            })
            if info["pts"] is not None:
                timestamps.append(info["pts"])

    if not packets:
        raise PvaError("no PVA syncword found")

    kind = {STREAM_VIDEO: "video", STREAM_AUDIO: "audio"}
    streams = [
        {
            "kind": kind[sid],
            "bytes": len(es_buffers[sid]),
            "crc32": _crc32_hex(es_buffers[sid]),
        }
        for sid in stream_order
    ]

    if len(timestamps) >= 2:
        duration = round((max(timestamps) - min(timestamps)) / PTS_FREQ_HZ, 6)
    else:
        duration = 0.0

    return {
        "streams": streams,
        "frames": len(packets),
        "resync_bytes": resync_bytes,
        "duration": duration,
        "packets": packets,
    }
