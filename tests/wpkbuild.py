"""Build synthetic WPK4 archives (valid and malformed) for tests."""
import struct
import zlib


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


class Rec:
    def __init__(self, delta, op, key, val=b""):
        self.delta = delta
        self.op = op
        self.key = key
        self.val = val

    def pack(self):
        kb = self.key if isinstance(self.key, bytes) else self.key.encode("utf-8")
        return struct.pack("<IBBH", self.delta, self.op, len(kb), len(self.val)) + kb + self.val


def lz_literals(raw):
    """Encode raw bytes as an LZ77 bitstream of pure literals (always legal)."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        take = min(8, n - i)
        out.append(0)
        out.extend(raw[i:i + take])
        i += take
    return bytes(out)


class Segment:
    def __init__(self, seg_id, records, first_lsn, codec=0, comp=None):
        self.seg_id = seg_id
        self.records = records
        self.first_lsn = first_lsn
        self.codec = codec
        self.comp = comp

    def payload(self):
        return b"".join(r.pack() for r in self.records)

    def lsn_range(self):
        lsn = self.first_lsn
        for i, r in enumerate(self.records):
            lsn += 0 if i == 0 else r.delta
        return self.first_lsn, lsn

    def sizes(self):
        raw = self.payload()
        comp = raw if self.codec == 0 else (self.comp if self.comp is not None else lz_literals(raw))
        return len(comp), len(raw), len(self.records)

    def blob(self, comp_len=None, uncomp_len=None, pcrc=None):
        raw = self.payload()
        comp = raw if self.codec == 0 else (self.comp if self.comp is not None else lz_literals(raw))
        body = comp[:comp_len] if comp_len is not None else comp
        c_out = len(body)
        u_out = len(raw) if uncomp_len is None else uncomp_len
        c_val = crc(raw) if pcrc is None else pcrc
        hdr = struct.pack("<4sIIII", b"SGMT", self.seg_id, 0, u_out, c_val)
        return hdr + body, c_out, u_out, len(self.records)


class Archive:
    def __init__(self, segments, flags=0):
        self.segments = segments
        self.flags = flags
        self.seg_comp_len = {}
        self.seg_uncomp_len = {}
        self.seg_crc = {}
        self.idx_comp_len = {}
        self.idx_uncomp_len = {}
        self.seg_off = {}
        self.idx_first = {}
        self.idx_last = {}
        self.idx_codec = {}
        self.idx_rec = {}
        self.index_offset = None
        self.index_len = None
        self.extra = b""
        self.magic = b"WPK4"
        self.version = 4
        self.hdr_flags = None
        self.hdr_seg_count = None
        self.hdr_reserved = 0
        self.hdr_crc = None

    def build(self):
        blobs = []
        offsets = []
        off = 32
        for s in self.segments:
            b, _, _, _ = s.blob(self.seg_comp_len.get(s.seg_id), self.seg_uncomp_len.get(s.seg_id), self.seg_crc.get(s.seg_id))
            offsets.append(self.seg_off.get(s.seg_id, off))
            off += len(b)
            blobs.append(b)
        index_offset = off if self.index_offset is None else self.index_offset
        index_len = 32 * len(self.segments) if self.index_len is None else self.index_len
        idx = bytearray()
        for i, s in enumerate(self.segments):
            fl, ll = s.lsn_range()
            fl = self.idx_first.get(s.seg_id, fl)
            ll = self.idx_last.get(s.seg_id, ll)
            codec = self.idx_codec.get(s.seg_id, s.codec)
            clen, ulen, nrec = s.sizes()
            clen = self.idx_comp_len.get(s.seg_id, clen)
            ulen = self.idx_uncomp_len.get(s.seg_id, ulen)
            rec = self.idx_rec.get(s.seg_id, nrec)
            idx += struct.pack("<QQIIIHH", fl, ll, offsets[i], clen, ulen, codec, rec)
        idx = bytes(idx)
        flags = self.flags if self.hdr_flags is None else self.hdr_flags
        seg_count = len(self.segments) if self.hdr_seg_count is None else self.hdr_seg_count
        hdr_no = struct.pack("<4sHHIQII", self.magic, self.version, flags, seg_count, index_offset, index_len, self.hdr_reserved)
        hcrc = crc(hdr_no) if self.hdr_crc is None else self.hdr_crc
        hdr = hdr_no + struct.pack("<I", hcrc)
        return hdr + b"".join(blobs) + idx + self.extra


def simple_archive(nseg=1, recs_per_seg=1, codec=0, flags=None):
    segs = []
    lsn = 1
    for s in range(nseg):
        recs = []
        for r in range(recs_per_seg):
            delta = 0 if r == 0 else 1
            recs.append(Rec(delta, 1, "k%04d" % r, b"v" * 16))
            lsn += delta
        segs.append(Segment(s, recs, lsn - (recs_per_seg - 1), codec=codec))
        lsn += 1
    fl = 1 if codec == 1 else 0
    return Archive(segs, flags if flags is not None else fl)
