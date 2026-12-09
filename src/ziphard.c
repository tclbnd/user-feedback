#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#if defined(__ARM_FEATURE_CRC32)
#include <arm_acle.h>
#endif

/* ---------------- little-endian helpers ---------------- */

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t read_u16_le(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}
static uint64_t read_u64_le(const uint8_t *p) {
    return (uint64_t)read_u32_le(p) | ((uint64_t)read_u32_le(p + 4) << 32);
}
static void write_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
}
static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF); p[3] = (uint8_t)((v >> 24) & 0xFF);
}
static void write_u64_le(uint8_t *p, uint64_t v) {
    write_u32_le(p, (uint32_t)(v & 0xFFFFFFFFULL));
    write_u32_le(p + 4, (uint32_t)(v >> 32));
}

/* ---------------- limits ---------------- */

#define ZPH_MAX_ENTRIES   65536u
#define ZPH_MAX_RAW       4194304u    /* 4 MiB uncompressed per entry */
#define ZPH_MAX_COMP      8388608u    /* 8 MiB compressed per entry   */
#define ZPH_MAX_TOTAL_RAW 67108864ull /* 64 MiB per archive           */
#define ZPH_MAX_NAME      255u

/* ---------------- CRC32 (table driven, incremental) ---------------- */

static uint32_t g_crc_tab[256];
static int g_crc_ready = 0;

static void crc_tab_init(void) {
    if (g_crc_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++)
            c = (c >> 1) ^ (0xEDB88320U & (uint32_t)(-(int32_t)(c & 1U)));
        g_crc_tab[i] = c;
    }
    g_crc_ready = 1;
}

/* crc carries the internal (non-finalized) state: init 0xFFFFFFFF, finalize with ~ */
static uint32_t crc32_update(uint32_t crc, const uint8_t *d, size_t n) {
#if defined(__ARM_FEATURE_CRC32)
    /* CRC32B/H/W/D instructions implement the CRC-32/ISO-HDLC state update */
    while (n > 0 && ((uintptr_t)d & 7u) != 0) { crc = __crc32b(crc, *d); d++; n--; }
    while (n >= 8) {
        uint64_t v;
        memcpy(&v, d, 8);
        crc = __crc32d(crc, v);
        d += 8;
        n -= 8;
    }
    while (n > 0) { crc = __crc32b(crc, *d); d++; n--; }
    return crc;
#else
    for (size_t i = 0; i < n; i++)
        crc = g_crc_tab[(crc ^ d[i]) & 0xFFU] ^ (crc >> 8);
    return crc;
#endif
}

/* ---------------- FNV-1a 64 ---------------- */

static uint64_t fnv1a_update(uint64_t h, const uint8_t *buf, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= buf[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

/* ---------------- entries ---------------- */

typedef struct {
    uint64_t local_offset; /* file offset of the LFH                */
    uint64_t cd_name_off;  /* file offset of the name inside the CD */
    uint64_t name_hash;    /* FNV-1a of the ASCII-lowercased name   */
    uint32_t raw_len;
    uint32_t comp_len;
    uint32_t crc32;
    uint32_t name_len;
    uint8_t  codec;
} Entry;

typedef struct { uint64_t h; uint32_t idx; } HashEnt;
typedef struct { uint64_t start, end; } Range;

static int cmp_hashent(const void *a, const void *b) {
    uint64_t x = ((const HashEnt *)a)->h, y = ((const HashEnt *)b)->h;
    return (x > y) - (x < y);
}
static int cmp_range(const void *a, const void *b) {
    const Range *x = (const Range *)a, *y = (const Range *)b;
    if (x->start != y->start) return (x->start > y->start) - (x->start < y->start);
    return (x->end > y->end) - (x->end < y->end);
}

/* ---------------- streaming reader over a bounded file region ---------------- */

typedef struct {
    FILE *f;
    uint64_t remaining; /* bytes left in the region (incl. buffered) */
    uint8_t buf[65536];
    size_t pos, len;
} Reader;

static int reader_open(Reader *r, FILE *f, uint64_t off, uint64_t len) {
    if (fseeko(f, (off_t)off, SEEK_SET) != 0) return -1;
    r->f = f;
    r->remaining = len;
    r->pos = 0;
    r->len = 0;
    return 0;
}

/* read exactly n bytes; 0 on success, -1 on region exhaustion or IO error */
static int reader_read(Reader *r, uint8_t *dst, size_t n) {
    if ((uint64_t)n > r->remaining) return -1;
    while (n > 0) {
        if (r->pos == r->len) {
            size_t want = sizeof(r->buf);
            if ((uint64_t)want > r->remaining) want = (size_t)r->remaining;
            if (want == 0) return -1;
            if (fread(r->buf, 1, want, r->f) != want) return -1;
            r->pos = 0;
            r->len = want;
        }
        size_t avail = r->len - r->pos;
        size_t take = avail < n ? avail : n;
        memcpy(dst, r->buf + r->pos, take);
        r->pos += take;
        r->remaining -= take;
        dst += take;
        n -= take;
    }
    return 0;
}

static int reader_getc(Reader *r) {
    if (r->pos == r->len) {
        uint8_t b;
        if (reader_read(r, &b, 1) != 0) return -1;
        return b;
    }
    r->remaining--;
    return r->buf[r->pos++];
}

/* ---------------- strict RFC 3629 UTF-8 ---------------- */

static int utf8_strict(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80) { i++; continue; }
        if (c >= 0xC2 && c <= 0xDF) {
            if (i + 1 >= n || (s[i + 1] & 0xC0) != 0x80) return 0;
            i += 2;
        } else if (c == 0xE0) {
            if (i + 2 >= n || s[i + 1] < 0xA0 || s[i + 1] > 0xBF || (s[i + 2] & 0xC0) != 0x80) return 0;
            i += 3;
        } else if ((c >= 0xE1 && c <= 0xEC) || (c >= 0xEE && c <= 0xEF)) {
            if (i + 2 >= n || (s[i + 1] & 0xC0) != 0x80 || (s[i + 2] & 0xC0) != 0x80) return 0;
            i += 3;
        } else if (c == 0xED) {
            if (i + 2 >= n || s[i + 1] < 0x80 || s[i + 1] > 0x9F || (s[i + 2] & 0xC0) != 0x80) return 0;
            i += 3;
        } else if (c == 0xF0) {
            if (i + 3 >= n || s[i + 1] < 0x90 || s[i + 1] > 0xBF ||
                (s[i + 2] & 0xC0) != 0x80 || (s[i + 3] & 0xC0) != 0x80) return 0;
            i += 4;
        } else if (c >= 0xF1 && c <= 0xF3) {
            if (i + 3 >= n || (s[i + 1] & 0xC0) != 0x80 ||
                (s[i + 2] & 0xC0) != 0x80 || (s[i + 3] & 0xC0) != 0x80) return 0;
            i += 4;
        } else if (c == 0xF4) {
            if (i + 3 >= n || s[i + 1] < 0x80 || s[i + 1] > 0x8F ||
                (s[i + 2] & 0xC0) != 0x80 || (s[i + 3] & 0xC0) != 0x80) return 0;
            i += 4;
        } else {
            return 0;
        }
    }
    return 1;
}

/* ---------------- path safety ---------------- */

static int path_safe(const uint8_t *s, size_t n) {
    if (n < 1 || n > ZPH_MAX_NAME) return 0;
    if (s[0] == '/' || s[n - 1] == '/') return 0;
    for (size_t i = 0; i < n; i++) {
        uint8_t c = s[i];
        if (c == 0x00 || c < 0x20 || c == 0x7F || c == '\\' || c == ':') return 0;
        if (c == '/' && s[i + 1] == '/') return 0; /* i+1 < n: trailing '/' rejected above */
    }
    /* segment check: no "." or ".." components ('.' and '/' are ASCII and
       never appear inside multi-byte UTF-8 sequences) */
    size_t seg = 0;
    for (size_t i = 0; i <= n; i++) {
        if (i == n || s[i] == '/') {
            size_t len = i - seg;
            if (len == 1 && s[seg] == '.') return 0;
            if (len == 2 && s[seg] == '.' && s[seg + 1] == '.') return 0;
            seg = i + 1;
        }
    }
    if (!utf8_strict(s, n)) return 0;
    return 1;
}

static uint8_t lower_ascii(uint8_t c) {
    return (c >= 'A' && c <= 'Z') ? (uint8_t)(c + 32) : c;
}

static uint64_t name_hash_lower(const uint8_t *s, size_t n) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < n; i++) {
        h ^= lower_ascii(s[i]);
        h *= 0x100000001b3ULL;
    }
    return h;
}

/* exact case-insensitive re-check of two names stored in the file */
static int names_equal_lower(FILE *f, const Entry *a, const Entry *b, int *io_err) {
    uint8_t na[ZPH_MAX_NAME], nb[ZPH_MAX_NAME];
    *io_err = 0;
    if (a->name_len != b->name_len) return 0;
    if (fseeko(f, (off_t)a->cd_name_off, SEEK_SET) != 0 ||
        fread(na, 1, a->name_len, f) != a->name_len) { *io_err = 1; return 0; }
    if (fseeko(f, (off_t)b->cd_name_off, SEEK_SET) != 0 ||
        fread(nb, 1, b->name_len, f) != b->name_len) { *io_err = 1; return 0; }
    for (uint32_t i = 0; i < a->name_len; i++)
        if (lower_ascii(na[i]) != lower_ascii(nb[i])) return 0;
    return 1;
}

/* ---------------- LZ77 token stream decoder ----------------
   tag < 0x80 : literal run of tag+1 bytes (1..128)
   tag >= 0x80: match, mlen = (tag & 0x7F)+3 (3..130), followed by a 2-byte
                big-endian dist (1..32768, dist <= out_pos); overlapping
                copies proceed byte by byte. The stream must consume the
                input exactly and produce exactly raw_len bytes. */
static int lz77_decode(Reader *r, uint8_t *out, size_t raw_len) {
    size_t op = 0;
    while (r->remaining > 0) {
        int tag = reader_getc(r);
        if (tag < 0) return -1;
        if (tag < 0x80) {
            size_t lit = (size_t)tag + 1;
            if ((uint64_t)lit > r->remaining) return -1;
            if (lit > raw_len - op) return -1;
            if (reader_read(r, out + op, lit) != 0) return -1;
            op += lit;
        } else {
            size_t mlen = (size_t)(tag & 0x7F) + 3;
            uint8_t db[2];
            if (r->remaining < 2) return -1;
            if (reader_read(r, db, 2) != 0) return -1;
            size_t dist = ((size_t)db[0] << 8) | (size_t)db[1];
            if (dist == 0 || dist > 32768) return -1;
            if (dist > op) return -1;
            if (mlen > raw_len - op) return -1;
            for (size_t k = 0; k < mlen; k++) {
                out[op] = out[op - dist];
                op++;
            }
        }
    }
    return (op == raw_len) ? 0 : -1;
}

/* ---------------- inner-EOCD scan (trailing-data diagnosis) ----------------
   Scans [8, fsz-24) for "ZPEO"; a candidate at p counts as a real inner EOCD
   when its cd_offset + cd_size == p. Returns 1 found, 0 not found, -1 IO. */
static int scan_inner_eocd(FILE *f, uint64_t fsz) {
    uint64_t start = 8;
    uint64_t end = fsz - 24;     /* candidate p in [start, end) */
    uint64_t read_end;
    uint8_t buf[65536 + 3];
    size_t carry = 0;
    uint64_t pos, abs_base;
    if (end <= start) return 0;
    read_end = end + 3;          /* 3 extra bytes catch straddling matches */
    if (fseeko(f, (off_t)start, SEEK_SET) != 0) return -1;
    pos = start;                 /* next file offset to read */
    abs_base = start;            /* absolute offset of buf[0] */
    while (pos < read_end) {
        size_t want = 65536;
        size_t got, total, limit;
        int repositioned = 0;
        if ((uint64_t)want > read_end - pos) want = (size_t)(read_end - pos);
        got = fread(buf + carry, 1, want, f);
        if (got != want) return -1;
        pos += got;
        total = carry + got;
        limit = total >= 4 ? total - 3 : 0;
        for (size_t i = 0; i < limit; i++) {
            uint64_t p = abs_base + i;
            if (p >= end) break;
            if (buf[i] == 'Z' && memcmp(buf + i, "ZPEO", 4) == 0) {
                uint8_t eo[24];
                uint64_t cdo;
                uint32_t cds;
                if (fseeko(f, (off_t)p, SEEK_SET) != 0) return -1;
                if (fread(eo, 1, 24, f) != 24) return -1;
                repositioned = 1;
                cdo = read_u64_le(eo + 8);
                cds = read_u32_le(eo + 16);
                if (cdo <= p && (uint64_t)(p - cdo) == (uint64_t)cds) return 1;
            }
        }
        if (repositioned && pos < read_end) {
            if (fseeko(f, (off_t)pos, SEEK_SET) != 0) return -1;
        }
        carry = total >= 3 ? 3 : total;
        memmove(buf, buf + total - carry, carry);
        abs_base = pos - carry;
    }
    return 0;
}

/* ---------------- decoder ---------------- */

static int decode_file(const char *path, uint64_t *out_digest, uint64_t *out_raw, uint32_t *out_entries) {
    const char *err = NULL;
    FILE *f = NULL;
    Entry *entries = NULL;
    HashEnt *hashes = NULL;
    Range *ranges = NULL;
    uint32_t entry_count = 0;
    uint64_t total_raw = 0;
    uint64_t digest = 0xcbf29ce484222325ULL;
    uint64_t cd_offset = 0, cd_end = 0, eocd_off = 0;
    uint32_t cd_size = 0;

    f = fopen(path, "rb");
    if (!f) { err = "IO_ERROR"; goto done; }
    if (fseeko(f, 0, SEEK_END) != 0) { err = "IO_ERROR"; goto done; }
    {
        off_t fsz_o = ftello(f);
        uint64_t fsz;
        uint8_t magic[8];
        uint8_t eo[24];
        if (fsz_o < 0) { err = "IO_ERROR"; goto done; }
        fsz = (uint64_t)fsz_o;
        if (fsz < 32) { err = "TRUNCATED"; goto done; }
        if (fseeko(f, 0, SEEK_SET) != 0 || fread(magic, 1, 8, f) != 8) { err = "IO_ERROR"; goto done; }
        if (memcmp(magic, "ZPHD01\0\0", 8) != 0) { err = "BAD_MAGIC"; goto done; }

        eocd_off = fsz - 24;
        if (fseeko(f, (off_t)eocd_off, SEEK_SET) != 0 || fread(eo, 1, 24, f) != 24) { err = "IO_ERROR"; goto done; }
        if (memcmp(eo, "ZPEO", 4) != 0) {
            int scan = 0;
            if (fsz > 32) scan = scan_inner_eocd(f, fsz);
            if (scan > 0) err = "TRAILING_DATA";
            else if (scan < 0) err = "IO_ERROR";
            else err = "BAD_HEADER";
            goto done;
        }
        entry_count = read_u32_le(eo + 4);
        cd_offset = read_u64_le(eo + 8);
        cd_size = read_u32_le(eo + 16);
        if (entry_count < 1 || entry_count > ZPH_MAX_ENTRIES) { err = "BAD_HEADER"; goto done; }
        if (read_u32_le(eo + 20) != 0) { err = "BAD_HEADER"; goto done; } /* flags */
        if (cd_offset < 8) { err = "BAD_OFFSET"; goto done; }
        if ((uint64_t)cd_size > eocd_off || cd_offset > eocd_off - (uint64_t)cd_size) { err = "BAD_OFFSET"; goto done; }
        if (cd_offset + (uint64_t)cd_size < eocd_off) { err = "TRAILING_DATA"; goto done; }
        cd_end = cd_offset + (uint64_t)cd_size;
    }

    entries = (Entry *)calloc(entry_count, sizeof(Entry));
    if (!entries) { err = "IO_ERROR"; goto done; }

    /* ---- pass 1: central directory ---- */
    {
        uint64_t cd_pos = cd_offset;
        uint8_t ch[32];
        uint8_t namebuf[ZPH_MAX_NAME];
        for (uint32_t i = 0; i < entry_count; i++) {
            uint8_t codec, reserved;
            uint32_t nlen, raw_len, comp_len, crc, reserved2;
            uint64_t loff, name_off;
            Entry *e;
            if (cd_end - cd_pos < 32) { err = "TRUNCATED"; goto done; }
            if (fseeko(f, (off_t)cd_pos, SEEK_SET) != 0 || fread(ch, 1, 32, f) != 32) { err = "IO_ERROR"; goto done; }
            if (memcmp(ch, "CDH1", 4) != 0) { err = "BAD_HEADER"; goto done; }
            codec = ch[4];
            reserved = ch[5];
            nlen = read_u16_le(ch + 6);
            raw_len = read_u32_le(ch + 8);
            comp_len = read_u32_le(ch + 12);
            crc = read_u32_le(ch + 16);
            loff = read_u64_le(ch + 20);
            reserved2 = read_u32_le(ch + 28);
            if (codec > 1) { err = "BAD_CODEC"; goto done; }
            if (reserved != 0) { err = "BAD_HEADER"; goto done; }
            if (nlen < 1 || nlen > ZPH_MAX_NAME) { err = "UNSAFE_PATH"; goto done; }
            if (raw_len > ZPH_MAX_RAW || comp_len > ZPH_MAX_COMP) { err = "BOMB_LIMIT"; goto done; }
            if (reserved2 != 0) { err = "BAD_HEADER"; goto done; }
            if (cd_end - cd_pos - 32 < nlen) { err = "TRUNCATED"; goto done; }
            name_off = cd_pos + 32;
            if (fseeko(f, (off_t)name_off, SEEK_SET) != 0 || fread(namebuf, 1, nlen, f) != nlen) { err = "IO_ERROR"; goto done; }
            if (!path_safe(namebuf, nlen)) { err = "UNSAFE_PATH"; goto done; }
            total_raw += raw_len;
            if (total_raw > ZPH_MAX_TOTAL_RAW) { err = "BOMB_LIMIT"; goto done; }
            e = &entries[i];
            e->local_offset = loff;
            e->cd_name_off = name_off;
            e->name_hash = name_hash_lower(namebuf, nlen);
            e->raw_len = raw_len;
            e->comp_len = comp_len;
            e->crc32 = crc;
            e->name_len = nlen;
            e->codec = codec;
            cd_pos += 32 + (uint64_t)nlen;
        }
        if (cd_pos != cd_end) { err = "BAD_HEADER"; goto done; } /* unconsumed CD bytes */
    }

    /* ---- pass 2: duplicate paths (ASCII case-insensitive) ---- */
    hashes = (HashEnt *)malloc((size_t)entry_count * sizeof(HashEnt));
    if (!hashes) { err = "IO_ERROR"; goto done; }
    for (uint32_t i = 0; i < entry_count; i++) {
        hashes[i].h = entries[i].name_hash;
        hashes[i].idx = i;
    }
    qsort(hashes, entry_count, sizeof(HashEnt), cmp_hashent);
    for (uint32_t i = 1; i < entry_count; i++) {
        if (hashes[i].h == hashes[i - 1].h) {
            int io_err = 0;
            if (names_equal_lower(f, &entries[hashes[i - 1].idx], &entries[hashes[i].idx], &io_err)) {
                err = "DUPLICATE_PATH"; goto done;
            }
            if (io_err) { err = "IO_ERROR"; goto done; }
        }
    }
    free(hashes); hashes = NULL;

    /* ---- pass 3: physical interval bounds + overlap bomb ---- */
    ranges = (Range *)malloc((size_t)entry_count * sizeof(Range));
    if (!ranges) { err = "IO_ERROR"; goto done; }
    for (uint32_t i = 0; i < entry_count; i++) {
        uint64_t lo = entries[i].local_offset;
        uint64_t span = 24ull + entries[i].name_len + entries[i].comp_len;
        uint64_t end;
        if (lo < 8 || lo > UINT64_MAX - span) { err = "BAD_OFFSET"; goto done; }
        end = lo + span;
        if (end > cd_offset) { err = "BAD_OFFSET"; goto done; }
        ranges[i].start = lo;
        ranges[i].end = end;
    }
    qsort(ranges, entry_count, sizeof(Range), cmp_range);
    for (uint32_t i = 1; i < entry_count; i++) {
        if (ranges[i].start < ranges[i - 1].end) { err = "OVERLAP_BOMB"; goto done; }
    }
    free(ranges); ranges = NULL;

    /* ---- pass 4: LFH cross-check, decode, CRC, digest (CDH order) ---- */
    {
        uint8_t lfh[24];
        uint8_t lfh_name[ZPH_MAX_NAME];
        uint8_t cd_name[ZPH_MAX_NAME];
        uint8_t chunk[65536];
        for (uint32_t i = 0; i < entry_count; i++) {
            Entry *e = &entries[i];
            uint64_t payload_off;
            if (fseeko(f, (off_t)e->local_offset, SEEK_SET) != 0 || fread(lfh, 1, 24, f) != 24) { err = "IO_ERROR"; goto done; }
            if (memcmp(lfh, "LFH1", 4) != 0) { err = "META_MISMATCH"; goto done; }
            if (lfh[4] != e->codec || lfh[5] != 0 ||
                read_u16_le(lfh + 6) != (uint16_t)e->name_len ||
                read_u32_le(lfh + 8) != e->raw_len ||
                read_u32_le(lfh + 12) != e->comp_len ||
                read_u32_le(lfh + 16) != e->crc32 ||
                read_u32_le(lfh + 20) != 0) { err = "META_MISMATCH"; goto done; }
            if (fread(lfh_name, 1, e->name_len, f) != e->name_len) { err = "IO_ERROR"; goto done; }
            if (fseeko(f, (off_t)e->cd_name_off, SEEK_SET) != 0 ||
                fread(cd_name, 1, e->name_len, f) != e->name_len) { err = "IO_ERROR"; goto done; }
            if (memcmp(lfh_name, cd_name, e->name_len) != 0) { err = "META_MISMATCH"; goto done; }

            digest = fnv1a_update(digest, cd_name, e->name_len);
            {
                uint8_t z = 0;
                digest = fnv1a_update(digest, &z, 1);
            }

            payload_off = e->local_offset + 24 + e->name_len;
            if (e->codec == 0) {
                uint32_t crc = 0xFFFFFFFFU;
                uint64_t rem;
                if (e->comp_len != e->raw_len) { err = "BAD_BITSTREAM"; goto done; }
                if (fseeko(f, (off_t)payload_off, SEEK_SET) != 0) { err = "IO_ERROR"; goto done; }
                rem = e->comp_len;
                while (rem > 0) {
                    size_t want = rem > sizeof(chunk) ? sizeof(chunk) : (size_t)rem;
                    if (fread(chunk, 1, want, f) != want) { err = "IO_ERROR"; goto done; }
                    crc = crc32_update(crc, chunk, want);
                    digest = fnv1a_update(digest, chunk, want);
                    rem -= want;
                }
                if ((~crc) != e->crc32) { err = "BAD_CRC"; goto done; }
            } else {
                uint8_t *out = (uint8_t *)malloc(e->raw_len ? e->raw_len : 1);
                Reader rd;
                uint32_t crc;
                if (!out) { err = "IO_ERROR"; goto done; }
                if (reader_open(&rd, f, payload_off, e->comp_len) != 0) { free(out); err = "IO_ERROR"; goto done; }
                if (lz77_decode(&rd, out, e->raw_len) != 0) { free(out); err = "BAD_BITSTREAM"; goto done; }
                crc = crc32_update(0xFFFFFFFFU, out, e->raw_len);
                if ((~crc) != e->crc32) { free(out); err = "BAD_CRC"; goto done; }
                digest = fnv1a_update(digest, out, e->raw_len);
                free(out);
            }
        }
    }

done:
    free(entries);
    free(hashes);
    free(ranges);
    if (f) fclose(f);
    if (err) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", err);
        return 1;
    }
    printf("{\"ok\":true,\"entries\":%u,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           entry_count, (unsigned long long)total_raw, (unsigned long long)digest);
    if (out_digest) *out_digest = digest;
    if (out_raw) *out_raw = total_raw;
    if (out_entries) *out_entries = entry_count;
    return 0;
}

static int run_bench(void) {
    const char *tmp = ".bench_tmp.zph";
    const uint32_t n_entries = 128;
    const uint32_t chunk_sz = 262144; /* 256 KiB * 128 = 32 MiB */
    FILE *f = fopen(tmp, "wb");
    if (!f) return 1;
    fwrite("ZPHD01\0\0", 1, 8, f);

    uint8_t *raw = (uint8_t *)malloc(chunk_sz);
    uint8_t *comp = (uint8_t *)malloc(chunk_sz + chunk_sz / 128 + 16);
    uint8_t *cd = (uint8_t *)malloc((size_t)n_entries * 64);
    if (!raw || !comp || !cd) { free(raw); free(comp); free(cd); fclose(f); return 1; }
    size_t cd_pos = 0;
    uint64_t off = 8;

    for (uint32_t i = 0; i < n_entries; i++) {
        for (uint32_t j = 0; j < chunk_sz; j++) {
            raw[j] = (uint8_t)((i * 31 + j * 17 + (j >> 5)) & 0xFF);
        }
        uint32_t crc = ~crc32_update(0xFFFFFFFFU, raw, chunk_sz);
        char name[32];
        uint16_t nlen = (uint16_t)snprintf(name, sizeof(name), "pkg/part_%03u.bin", i);
        /* mixed codecs: odd entries use a literal-run LZ77 stream */
        uint8_t codec = (i & 1u) ? 1 : 0;
        const uint8_t *payload = raw;
        uint32_t payload_len = chunk_sz;
        if (codec == 1) {
            size_t cp = 0;
            for (uint32_t j = 0; j < chunk_sz; j += 128) {
                uint32_t lit = chunk_sz - j < 128 ? chunk_sz - j : 128;
                comp[cp++] = (uint8_t)(lit - 1);
                memcpy(comp + cp, raw + j, lit);
                cp += lit;
            }
            payload = comp;
            payload_len = (uint32_t)cp;
        }
        uint8_t lfh[24];
        memset(lfh, 0, sizeof(lfh));
        memcpy(lfh, "LFH1", 4);
        lfh[4] = codec;
        write_u16_le(lfh + 6, nlen);
        write_u32_le(lfh + 8, chunk_sz);
        write_u32_le(lfh + 12, payload_len);
        write_u32_le(lfh + 16, crc);
        fwrite(lfh, 1, 24, f);
        fwrite(name, 1, nlen, f);
        fwrite(payload, 1, payload_len, f);

        uint8_t *c = cd + cd_pos;
        memset(c, 0, 32);
        memcpy(c, "CDH1", 4);
        c[4] = codec;
        write_u16_le(c + 6, nlen);
        write_u32_le(c + 8, chunk_sz);
        write_u32_le(c + 12, payload_len);
        write_u32_le(c + 16, crc);
        write_u64_le(c + 20, off);
        memcpy(c + 32, name, nlen);
        cd_pos += 32 + nlen;
        off += 24 + (uint64_t)nlen + payload_len;
    }

    uint64_t cd_off = off;
    fwrite(cd, 1, cd_pos, f);
    uint8_t eocd[24];
    memset(eocd, 0, sizeof(eocd));
    memcpy(eocd, "ZPEO", 4);
    write_u32_le(eocd + 4, n_entries);
    write_u64_le(eocd + 8, cd_off);
    write_u32_le(eocd + 16, (uint32_t)cd_pos);
    fwrite(eocd, 1, 24, f);
    fclose(f);
    free(raw);
    free(comp);
    free(cd);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t digest = 0, raw_bytes = 0;
    uint32_t entries = 0;
    int rc = decode_file(tmp, &digest, &raw_bytes, &entries);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);
    if (rc != 0) return rc;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = (double)raw_bytes / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"entries\":%u,\"raw_bytes\":%llu,\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           entries, (unsigned long long)raw_bytes, (unsigned long long)digest,
           sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    crc_tab_init();
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        return decode_file(argv[2], NULL, NULL, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    fprintf(stderr, "usage: ziphard <decode file | bench>\n");
    return 2;
}
