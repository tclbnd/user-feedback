"""TechnoTrend MPEG-2 PVA (``.pva``) broadcast demuxer.

A PVA stream is a sequence of packets with an 8-byte header written by
TechnoTrend DVB capture hardware::

    offset  size  field
    0       2     sync word ``AV`` (0x41 0x56)
    2       1     stream id (1 = video, 2 = audio)
    3       1     continuity counter (per stream, wraps at 256)
    4       1     reserved (0x55)
    5       1     flags
    6       2     payload length (big endian, excludes the 8-byte header)

Video packets may carry a 32-bit, 90 kHz PTS prefix (flag ``0x10``) made of
non-elementary ``pre_bytes``; trailing stuffing is exposed as ``post_bytes``.

Audio packets embed a plain MPEG-2 PES packet.  A PES packet may span several
PVA packets (``continue_pes``); video packets are allowed to be interleaved in
the middle of a split audio PES because reassembly is keyed by stream id.
Corrupted audio start packets and stray/garbage bytes before or between
packets are recovered automatically, with every skipped byte counted as a
resync event.
"""
import struct
import zlib

PVA_MAGIC = b"AV"
STREAM_VIDEO = 1
STREAM_AUDIO = 2
_STREAM_NAMES = {STREAM_VIDEO: "video", STREAM_AUDIO: "audio"}

# Video flag bits.
VIDEO_FLAG_PTS = 0x10        # 4-byte 32-bit 90 kHz PTS prefix present
VIDEO_FLAG_FIRST = 0x01      # first PVA packet of a video frame
VIDEO_PREFIX_LEN = 4         # size of the 32-bit PTS prefix
PTS_TICKS = 90000            # 90 kHz clock
PES_START = b"\x00\x00\x01"  # MPEG-2 PES start code prefix
PES_MIN_HEADER = 9           # start code(3)+stream id(1)+length(2)+
                             # PES flags(2)+header data length(1)


class PvaError(ValueError):
    """Raised only when no PVA sync word can be found in the data."""


def _crc32_hex(buf) -> str:
    return "%08x" % (zlib.crc32(buf) & 0xFFFFFFFF)


def _parse_pes_pts(stamp: bytes) -> int:
    """Decode the 5-byte 33-bit 90 kHz PTS field of an MPEG-2 PES header.

    Layout (the ``marker`` bits must all read 1)::

        0010xxxx xxx1xxxx xxxxxxx1 xxxxxxxx xxxxxxx1
    """
    if len(stamp) != 5:
        raise ValueError("short PTS field")
    if ((stamp[0] & 0xF1) != 0x21 or (stamp[2] & 0x01) != 0x01 or
            (stamp[4] & 0x01) != 0x01):
        raise ValueError("bad PTS marker bits")
    return (((stamp[0] & 0x0E) << 29) | (stamp[1] << 22) |
            ((stamp[2] & 0xFE) << 14) | (stamp[3] << 7) |
            (stamp[4] >> 1))


class _AudioPes:
    """Reassembly state for one audio MPEG-2 PES packet."""

    def __init__(self, pts, header_len, expected_es_len):
        self.pts = pts
        self.header_len = header_len            # PES header bytes consumed
        self.expected_es_len = expected_es_len  # ES bytes in PES or None
        self.es = bytearray()
        self.pva_packets = 1                    # PVA packets carrying the PES


class PvaDemuxer:
    """Incremental PVA demuxer/parser."""

    def __init__(self, data: bytes):
        self.data = bytes(data)
        self.pos = 0
        self.packets = []
        self.resync_bytes = 0
        self.resync_events = 0
        # Reassembly slot per audio stream id; a split audio PES survives
        # interleaved video packets because it is keyed by stream id.
        self._audio_pes = {}
        self._es_buffers = {}                   # stream id -> elementary bytes

    # ------------------------------------------------------------------ #
    # low-level helpers
    # ------------------------------------------------------------------ #
    def _resync(self) -> bool:
        """Skip non-sync garbage and stop at the next valid ``AV`` header.

        A candidate is only accepted when its full 8-byte header and declared
        payload fit inside the buffer, which avoids latching onto random
        ``AV`` byte pairs inside payload data.
        """
        data = self.data
        n = len(data)
        start = self.pos
        probe = self.pos
        while probe < n:
            idx = data.find(PVA_MAGIC, probe)
            if idx < 0:
                break
            if idx + 8 <= n:
                length = struct.unpack_from(">H", data, idx + 6)[0]
                if idx + 8 + length <= n:
                    self.pos = idx
                    skipped = idx - start
                    if skipped:
                        self.resync_bytes += skipped
                        self.resync_events += 1
                    return True
            probe = idx + 1
        # Nothing usable remains: consume the tail as garbage.
        if n > start:
            self.resync_bytes += n - start
            self.resync_events += 1
        self.pos = n
        return False

    def _append_es(self, sid, chunk):
        if not chunk:
            return
        buf = self._es_buffers.get(sid)
        if buf is None:
            buf = bytearray()
            self._es_buffers[sid] = buf
        buf.extend(chunk)

    # ------------------------------------------------------------------ #
    # stream handlers
    # ------------------------------------------------------------------ #
    def _handle_video(self, counter, flags, payload):
        pre_bytes = 0
        post_bytes = 0
        pts = None
        es = payload
        if flags & VIDEO_FLAG_PTS:
            if len(payload) < VIDEO_PREFIX_LEN:
                # Malformed PTS packet: keep the prefix accounting honest and
                # treat the short payload as non-elementary prefix bytes.
                pre_bytes = len(payload)
                es = b""
            else:
                pre_bytes = VIDEO_PREFIX_LEN
                pts = struct.unpack_from(">I", payload, 0)[0]
                es = payload[VIDEO_PREFIX_LEN:]
        # MPEG video stuffing is 0xFF; trailing fillers are not ES data.
        end = len(es)
        while end and es[end - 1] == 0xFF:
            end -= 1
        post_bytes = len(es) - end
        es = es[:end]
        self._append_es(STREAM_VIDEO, es)
        self.packets.append({
            "stream": "video",
            "counter": counter,
            "pts": pts,
            "pre_bytes": pre_bytes,
            "post_bytes": post_bytes,
            "size": len(payload),
            "crc32": _crc32_hex(payload),
        })

    def _start_audio_pes(self, sid, counter, payload):
        """Parse an audio PVA packet that begins a new MPEG-2 PES packet."""
        pes = None
        pts = None
        header_len = 0
        es = b""
        corrupted = False
        reason = None

        if len(payload) < PES_MIN_HEADER or payload[:3] != PES_START:
            corrupted, reason = True, "missing PES start code"
        else:
            stream_id = payload[3]
            # Audio PES stream ids: 0xC0-0xDF, plus private_stream_1 (0xBD,
            # used for AC3 in some captures).
            if not (stream_id == 0xBD or 0xC0 <= stream_id <= 0xDF):
                corrupted = True
                reason = "non-audio PES stream_id 0x%02x" % stream_id
            else:
                pes_len = struct.unpack_from(">H", payload, 4)[0]
                pts_dts_flags = payload[7] & 0xC0
                header_data_len = payload[8]
                header_len = PES_MIN_HEADER + header_data_len
                if len(payload) < header_len:
                    corrupted, reason = True, "truncated PES header"
                else:
                    if pts_dts_flags in (0x80, 0xC0):  # PTS only / PTS+DTS
                        try:
                            pts = _parse_pes_pts(payload[9:14])
                        except ValueError as exc:
                            corrupted, reason = True, str(exc)
                    if not corrupted:
                        es = payload[header_len:]
                        # PES_packet_length counts every byte after the 2-byte
                        # length field, i.e. the PES header minus those 6 bytes
                        # plus all elementary stream bytes of this PES.  Some
                        # recorders (and truncated captures) do not honour it,
                        # in which case the PES also ends at the next start
                        # code / EOF.
                        if pes_len == 0:
                            expected_es = None       # ends at next start code
                        else:
                            expected_es = pes_len - (header_len - 6)
                        pes = _AudioPes(pts, header_len, expected_es)

        if corrupted:
            # Recovery: drop the bad start packet, abandon any half-finished
            # PES on this stream and wait for the next clean start code.
            self._audio_pes.pop(sid, None)
            self.packets.append({
                "stream": "audio",
                "counter": counter,
                "pts": None,
                "size": len(payload),
                "crc32": _crc32_hex(payload),
                "pes_start": True,
                "continue_pes": False,
                "pes_complete": False,
                "corrupted": True,
                "error": reason,
            })
            return

        self.packets.append({
            "stream": "audio",
            "counter": counter,
            "pts": pts,
            "size": len(payload),
            "crc32": _crc32_hex(payload),
            "pes_start": True,
            "continue_pes": False,
            "pes_complete": False,
            "corrupted": False,
        })
        self._audio_pes[sid] = pes
        if self._feed_audio(sid, pes, es):
            self._close_audio(sid, pes)

    def _continue_audio_pes(self, sid, counter, payload):
        """Feed an audio PVA packet that continues an in-progress PES packet."""
        pes = self._audio_pes.get(sid)
        if pes is None:
            # Continuation without a valid start: recover by dropping it.
            self.packets.append({
                "stream": "audio",
                "counter": counter,
                "pts": None,
                "size": len(payload),
                "crc32": _crc32_hex(payload),
                "pes_start": False,
                "continue_pes": True,
                "pes_complete": False,
                "corrupted": True,
                "error": "continuation without PES start",
            })
            return
        pes.pva_packets += 1
        self.packets.append({
            "stream": "audio",
            "counter": counter,
            "pts": pes.pts,
            "size": len(payload),
            "crc32": _crc32_hex(payload),
            "pes_start": False,
            "continue_pes": True,
            "pes_complete": False,
            "corrupted": False,
        })
        if self._feed_audio(sid, pes, payload):
            self._close_audio(sid, pes)

    def _feed_audio(self, sid, pes, es_chunk) -> bool:
        """Append elementary bytes; True when the declared ES length is met."""
        pes.es.extend(es_chunk)
        self._append_es(sid, es_chunk)
        if pes.expected_es_len is None:
            # PES_packet_length == 0 / unknown: wait for the next start code
            # or end of file rather than guessing a length.
            return False
        return len(pes.es) >= pes.expected_es_len

    def _mark_start_complete(self, sid, pts, pva_packets):
        """Flag the start packet of a now-finished PES on ``sid``."""
        for pkt in reversed(self.packets):
            if (pkt["stream"] == "audio" and pkt.get("pes_start") and
                    pkt["pts"] == pts and not pkt["pes_complete"] and
                    not pkt["corrupted"]):
                pkt["pes_complete"] = True
                pkt["pes_packets"] = pva_packets
                return

    def _close_audio(self, sid, pes):
        self._audio_pes.pop(sid, None)
        self._mark_start_complete(sid, pes.pts, pes.pva_packets)

    # ------------------------------------------------------------------ #
    # driver
    # ------------------------------------------------------------------ #
    def parse(self) -> dict:
        data = self.data
        n = len(data)
        while self.pos < n:
            if not self._resync():
                break
            off = self.pos
            sid = data[off + 2]
            counter = data[off + 3]
            flags = data[off + 5]
            length = struct.unpack_from(">H", data, off + 6)[0]
            payload = data[off + 8:off + 8 + length]
            self.pos = off + 8 + length

            if sid == STREAM_VIDEO:
                self._handle_video(counter, flags, payload)
            elif sid == STREAM_AUDIO:
                if payload[:3] == PES_START:
                    # A new start code implicitly terminates any PES that was
                    # still open on this stream (length field missing/untrusted).
                    open_pes = self._audio_pes.pop(sid, None)
                    if open_pes is not None:
                        self._mark_start_complete(sid, open_pes.pts,
                                                  open_pes.pva_packets)
                    self._start_audio_pes(sid, counter, payload)
                else:
                    self._continue_audio_pes(sid, counter, payload)
            else:
                # Unknown stream id: resync on the next header instead of
                # aborting the whole demux.
                self.resync_bytes += 8 + length
                self.resync_events += 1

        # A PES still open at EOF is reported as complete-at-EOF; its start
        # packet keeps pes_complete=False so callers can spot truncation.
        for sid in list(self._audio_pes):
            pes = self._audio_pes.pop(sid)
            for pkt in reversed(self.packets):
                if (pkt["stream"] == "audio" and pkt.get("pes_start") and
                        pkt["pts"] == pes.pts and not pkt["pes_complete"] and
                        not pkt["corrupted"]):
                    pkt["pes_packets"] = pes.pva_packets
                    break

        return self._summary()

    def _summary(self) -> dict:
        streams = []
        for sid in sorted(self._es_buffers):
            buf = self._es_buffers[sid]
            streams.append({
                "kind": _STREAM_NAMES.get(sid, "stream%d" % sid),
                "bytes": len(buf),
                "crc32": _crc32_hex(buf),
            })

        all_pts = [p["pts"] for p in self.packets if p["pts"] is not None]
        if len(all_pts) >= 2:
            duration = round((max(all_pts) - min(all_pts)) / PTS_TICKS, 6)
        else:
            duration = 0.0

        return {
            "streams": streams,
            "frames": len(self.packets),
            "resync_bytes": self.resync_bytes,
            "resync_events": self.resync_events,
            "duration": duration,
            "packets": self.packets,
        }


def parse(data: bytes) -> dict:
    """Demux a complete TechnoTrend PVA byte string into a summary dict."""
    if not isinstance(data, (bytes, bytearray)):
        raise PvaError("PVA input must be bytes")
    data = bytes(data)
    if len(data) < 8 or data.find(PVA_MAGIC) < 0:
        raise PvaError("missing PVA syncword")
    return PvaDemuxer(data).parse()
