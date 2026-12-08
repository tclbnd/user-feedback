#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#if defined(__aarch64__) && defined(__clang__)
#include <arm_acle.h>
#endif

/* ---- PNX2 error codes (see README contract) ---- */
typedef enum {
    PNX_OK = 0,
    E_BAD_MAGIC,
    E_TRUNCATED,
    E_BAD_CRC,
    E_BAD_CHUNK,
    E_BAD_HEADER,
    E_BAD_PLTE,
    E_BAD_TRNS,
    E_BAD_BITSTREAM,
    E_BAD_FILTER,
    E_BAD_INDEX,
    E_BOMB_LIMIT,
    E_TRAILING_BYTES,
    E_IO
} PnxErr;

static const char *pnx_err_name(PnxErr e) {
    switch (e) {
        case PNX_OK:            return "OK";
        case E_BAD_MAGIC:       return "BAD_MAGIC";
        case E_TRUNCATED:       return "TRUNCATED";
        case E_BAD_CRC:         return "BAD_CRC";
        case E_BAD_CHUNK:       return "BAD_CHUNK";
        case E_BAD_HEADER:      return "BAD_HEADER";
        case E_BAD_PLTE:        return "BAD_PLTE";
        case E_BAD_TRNS:        return "BAD_TRNS";
        case E_BAD_BITSTREAM:   return "BAD_BITSTREAM";
        case E_BAD_FILTER:      return "BAD_FILTER";
        case E_BAD_INDEX:       return "BAD_INDEX";
        case E_BOMB_LIMIT:      return "BOMB_LIMIT";
        case E_TRAILING_BYTES:  return "TRAILING_BYTES";
        case E_IO:              return "IO_ERROR";
    }
    return "BAD_CHUNK";
}

#define PNX_MAX_RAW_BYTES   (64u * 1024u * 1024u) /* h*(1+w*bpp) ceiling */
#define PNX_MAX_META_BYTES   (64u * 1024u)
#define PNX_IO_BLOCK         (1u << 16)
#define PNX_RING_SIZE        (1u << 16)             /* > max back-distance 32768 */
#define PNX_FNV_OFFSET       14695981039346656037ULL
#define PNX_FNV_PRIME        1099511628211ULL

/* The decode hot path is byte/symbol oriented: force inlining so the compiler
 * can keep reader/sink state in registers across the inner loops. */
#if defined(__clang__) || defined(__GNUC__)
#define PNX_HOT_INLINE static inline __attribute__((always_inline))
#else
#define PNX_HOT_INLINE static inline
#endif

static const uint8_t PNX_MAGIC[8] = {'P', 'N', 'X', '2', '\r', '\n', 0x1a, '\n'};

static uint32_t crc32_table[256];
static int crc32_ready = 0;

static void crc32_init(void) {
    if (crc32_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc32_table[i] = c;
    }
    crc32_ready = 1;
}

#if defined(__aarch64__) && defined(__clang__)
/* Apple Silicon / ARMv8 CRC extension: same reflected IEEE 802.3 polynomial. */
__attribute__((target("crc")))
static uint32_t crc32_hw(uint32_t c, const uint8_t *buf, size_t len) {
    while (len >= 8) {
        uint64_t v;
        memcpy(&v, buf, sizeof(v));
        c = (uint32_t)__crc32d(c, v);
        buf += 8;
        len -= 8;
    }
    if (len >= 4) {
        uint32_t v;
        memcpy(&v, buf, sizeof(v));
        c = __crc32w(c, v);
        buf += 4;
        len -= 4;
    }
    while (len > 0) {
        c = __crc32b(c, *buf);
        buf++;
        len--;
    }
    return c;
}
#endif

PNX_HOT_INLINE uint32_t crc32_update(uint32_t crc, const uint8_t *buf, size_t len) {
    uint32_t c = crc ^ 0xFFFFFFFFu;
#if defined(__aarch64__) && defined(__clang__)
    c = crc32_hw(c, buf, len);
#else
    for (size_t i = 0; i < len; i++) c = crc32_table[(c ^ buf[i]) & 0xFFu] ^ (c >> 8);
#endif
    return c ^ 0xFFFFFFFFu;
}

static uint32_t rd_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static void wr_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)(v & 0xFFu);
}

PNX_HOT_INLINE uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

PNX_HOT_INLINE uint8_t paeth_pred(uint8_t a, uint8_t b, uint8_t c) {
    int p = (int)a + (int)b - (int)c;
    int pa = p >= (int)a ? p - (int)a : (int)a - p;
    int pb = p >= (int)b ? p - (int)b : (int)b - p;
    int pc = p >= (int)c ? p - (int)c : (int)c - p;
    if (pa <= pb && pa <= pc) return a;
    return (pb <= pc) ? b : c;
}

static int bpp_for_color(uint8_t ct) {
    switch (ct) {
        case 0: return 1;
        case 2: return 3;
        case 3: return 1;
        case 6: return 4;
        default: return 0;
    }
}

typedef struct {
    uint32_t w, h;
    uint8_t ct, bpp;
    size_t stride;      /* w * bpp, proven <= PNX_MAX_RAW_BYTES */
    size_t line_size;   /* 1 + stride (filter tag + filtered bytes) */
    size_t raw_expected;/* h * line_size */
    uint8_t plte[768];
    uint32_t plte_len;
    uint32_t plte_entries;
    uint8_t trns[256];
    uint32_t trns_len;
    uint64_t *seg_off;  /* file offset of each IDAT chunk data */
    uint32_t *seg_len;  /* length of each IDAT chunk data */
    size_t nseg, capseg;
    uint64_t idat_total;
    uint64_t chunks;
    uint64_t idat_chunks;
    uint64_t meta_count;
    uint64_t meta_total;
} Container;

static void container_free(Container *c) {
    free(c->seg_off);
    free(c->seg_len);
    c->seg_off = NULL;
    c->seg_len = NULL;
}

static int seg_add(Container *c, uint64_t off, uint32_t len) {
    if (c->nseg == c->capseg) {
        size_t nc = c->capseg ? c->capseg * 2 : 16;
        uint64_t *no = (uint64_t *)realloc(c->seg_off, nc * sizeof(*no));
        uint32_t *nl = (uint32_t *)realloc(c->seg_len, nc * sizeof(*nl));
        if (!no || !nl) { free(no); free(nl); return 0; }
        c->seg_off = no;
        c->seg_len = nl;
        c->capseg = nc;
    }
    c->seg_off[c->nseg] = off;
    c->seg_len[c->nseg] = len;
    c->nseg++;
    c->idat_total += len;
    return 1;
}

/* Read exactly n bytes; returns 0 ok, 1 unexpected EOF, -1 IO error. */
static int read_full(FILE *f, void *buf, size_t n, uint64_t *pos) {
    uint8_t *p = (uint8_t *)buf;
    size_t done = 0;
    while (done < n) {
        size_t g = fread(p + done, 1, n - done, f);
        if (g == 0) return ferror(f) ? -1 : 1;
        done += g;
        if (pos) *pos += (uint64_t)g;
    }
    return 0;
}

static int chunk_type_is_letters(const char t[4]) {
    for (int i = 0; i < 4; i++) {
        uint8_t c = (uint8_t)t[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'))) return 0;
    }
    return 1;
}

/* Strict UTF-8 validation (no overlong / surrogate / out-of-range). */
static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        uint32_t cp;
        size_t need;
        if (c < 0x80) { i++; continue; }
        if ((c & 0xE0u) == 0xC0u) { need = 2; cp = c & 0x1Fu; if (c < 0xC2u) return 0; }
        else if ((c & 0xF0u) == 0xE0u) { need = 3; cp = c & 0x0Fu; }
        else if ((c & 0xF8u) == 0xF0u) { need = 4; cp = c & 0x07u; }
        else return 0;
        if (i + need > n) return 0;
        for (size_t j = 1; j < need; j++) {
            uint8_t d = s[i + j];
            if ((d & 0xC0u) != 0x80u) return 0;
            cp = (cp << 6) | (d & 0x3Fu);
        }
        if (need == 3 && cp < 0x800u) return 0;
        if (need == 4 && (cp < 0x10000u || cp > 0x10FFFFu)) return 0;
        if (cp > 0x10FFFFu || (cp >= 0xD800u && cp <= 0xDFFFu)) return 0;
        i += need;
    }
    return 1;
}

/* meta payload grammar: key NUL value; non-empty, UTF-8, no C0/DEL controls. */
static int meta_payload_valid(const uint8_t *d, size_t n) {
    if (n < 3) return 0;
    size_t z = (size_t)-1;
    for (size_t i = 0; i < n; i++) {
        if (d[i] == 0) { z = i; break; }
    }
    if (z == (size_t)-1 || z == 0 || z + 1 == n) return 0;
    for (size_t i = 0; i < n; i++) {
        if (i == z) continue;
        uint8_t c = d[i];
        if (c < 0x20 || c == 0x7F) return 0;
    }
    return utf8_valid(d, z) && utf8_valid(d + z + 1, n - z - 1);
}

static int write_chunk(FILE *fp, const char type[4], const uint8_t *data, uint32_t len) {
    uint8_t hdr[8];
    wr_be32(hdr, len);
    memcpy(hdr + 4, type, 4);
    uint32_t crc = crc32_update(0, (const uint8_t *)type, 4);
    if (len) crc = crc32_update(crc, data, len);
    uint8_t cb[4];
    wr_be32(cb, crc);
    return fwrite(hdr, 1, 8, fp) == 8 && (!len || fwrite(data, 1, len, fp) == len) && fwrite(cb, 1, 4, fp) == 4;
}

/* ---- Streaming PNX2 writer ---- */

/* Splits the concatenated IDAT payload into fixed-size consecutive IDAT chunks,
 * each with its own CRC. No whole-image compression buffer is ever allocated. */
typedef struct {
    FILE *fp;
    uint8_t buf[PNX_IO_BLOCK];
    size_t len;
} IdatChunker;

static int idat_flush(IdatChunker *z) {
    if (z->len == 0) return 1;
    int ok = write_chunk(z->fp, "IDAT", z->buf, (uint32_t)z->len);
    z->len = 0;
    return ok;
}

static int idat_push(IdatChunker *z, const uint8_t *d, size_t n) {
    while (n > 0) {
        size_t room = sizeof(z->buf) - z->len;
        size_t cp = n < room ? n : room;
        memcpy(z->buf + z->len, d, cp);
        z->len += cp;
        d += cp;
        n -= cp;
        if (z->len == sizeof(z->buf) && !idat_flush(z)) return 0;
    }
    return 1;
}

/* LSB-first bit writer matching the decoder's symbol layout. */
typedef struct {
    IdatChunker *z;
    uint64_t acc;
    int nbits;
} BitEnc;

static int bw_bit(BitEnc *w, int bit) {
    w->acc |= (uint64_t)(bit & 1) << w->nbits;
    w->nbits++;
    if (w->nbits == 8) {
        uint8_t b = (uint8_t)(w->acc & 0xFFu);
        if (!idat_push(w->z, &b, 1)) return 0;
        w->acc = 0;
        w->nbits = 0;
    }
    return 1;
}

static int bw_bits_lsb(BitEnc *w, uint32_t v, int nbits) {
    for (int i = 0; i < nbits; i++) {
        if (!bw_bit(w, (int)((v >> i) & 1u))) return 0;
    }
    return 1;
}

static int bw_literal(BitEnc *w, uint8_t v) {
    if (!bw_bit(w, 0)) return 0;            /* control bit: literal */
    return bw_bits_lsb(w, v, 8);
}

static int bw_flush(BitEnc *w) {
    if (w->nbits > 0) {
        /* Upper bits of the final byte stay zero -> clean padding. */
        uint8_t b = (uint8_t)(w->acc & 0xFFu);
        if (!idat_push(w->z, &b, 1)) return 0;
        w->acc = 0;
        w->nbits = 0;
    }
    return 1;
}

typedef int (*PnxRowFn)(void *ctx, uint32_t y, uint8_t *row);

typedef struct {
    const uint8_t *px;
    size_t stride;
} MemRowCtx;

static int mem_row_provider(void *ctx, uint32_t y, uint8_t *row) {
    MemRowCtx *m = (MemRowCtx *)ctx;
    memcpy(row, m->px + (size_t)y * m->stride, m->stride);
    return 1;
}

typedef struct {
    uint32_t w;
    uint8_t bpp;
} PatternRowCtx;

/* Deterministic replay pattern for the 32 MiB benchmark; row generated on demand. */
static int pattern_row_provider(void *ctx, uint32_t y, uint8_t *row) {
    PatternRowCtx *p = (PatternRowCtx *)ctx;
    for (uint32_t x = 0; x < p->w; x++) {
        for (int k = 0; k < p->bpp; k++) {
            row[(size_t)x * p->bpp + k] =
                (uint8_t)((x * 7u + y * 13u + (uint32_t)k * 29u) & 0xFFu);
        }
    }
    return 1;
}

static int encode_stream(uint32_t w, uint32_t h, uint8_t ct,
                         const uint8_t *plte, uint32_t plte_len,
                         const char *out_path, PnxRowFn row_fn, void *row_ctx) {
    int bpp = bpp_for_color(ct);
    if (!bpp || !w || !h) return 0;
    uint64_t stride64 = (uint64_t)w * (uint64_t)bpp;
    __uint128_t total128 = (__uint128_t)h * ((__uint128_t)1 + stride64);
    if (total128 > PNX_MAX_RAW_BYTES) return 0;
    size_t stride = (size_t)stride64;
    uint32_t raw_len = (uint32_t)total128; /* <= 64 MiB */

    FILE *fp = fopen(out_path, "wb");
    if (!fp) return 0;
    int ok = (fwrite(PNX_MAGIC, 1, 8, fp) == 8);

    uint8_t ihdr[17] = {0};
    wr_be32(ihdr, w);
    wr_be32(ihdr + 4, h);
    ihdr[8] = 8;
    ihdr[9] = ct;
    if (ok) ok = write_chunk(fp, "IHDR", ihdr, 17);
    if (ok && plte && plte_len) ok = write_chunk(fp, "PLTE", plte, plte_len);

    IdatChunker z;
    memset(&z, 0, sizeof(z));
    z.fp = fp;
    BitEnc bw;
    memset(&bw, 0, sizeof(bw));
    bw.z = &z;

    uint8_t hdr8[8] = {0};
    wr_be32(hdr8, raw_len); /* flags=0 and 3 pad bytes already zero */
    if (ok) ok = idat_push(&z, hdr8, 8);

    uint8_t *row = (uint8_t *)malloc(stride ? stride : 1);
    if (!row) { fclose(fp); return 0; }

    for (uint32_t y = 0; ok && y < h; y++) {
        uint8_t tag = 0; /* filter None */
        if (!bw_literal(&bw, tag)) { ok = 0; break; }
        if (!row_fn(row_ctx, y, row)) { ok = 0; break; }
        for (size_t x = 0; x < stride; x++) {
            if (!bw_literal(&bw, row[x])) { ok = 0; break; }
        }
    }
    free(row);

    if (ok) ok = bw_flush(&bw);
    if (ok) ok = idat_flush(&z);
    if (ok) ok = write_chunk(fp, "IEND", NULL, 0);
    if (fclose(fp) != 0) ok = 0;
    return ok;
}

static int encode_raw(uint32_t w, uint32_t h, uint8_t ct, const uint8_t *px,
                      size_t px_len, const uint8_t *plte, uint32_t plte_len,
                      const char *out_path) {
    int bpp = bpp_for_color(ct);
    if (!bpp || !w || !h) return 0;
    size_t stride = (size_t)w * (size_t)bpp;
    if (px_len < (size_t)h * stride) return 0;
    MemRowCtx ctx;
    ctx.px = px;
    ctx.stride = stride;
    return encode_stream(w, h, ct, plte, plte_len, out_path, mem_row_provider, &ctx);
}

/* ---- Pass 1: sequential container scan, CRC verification and ordering ---- */

static PnxErr scan_container(FILE *fp, Container *c) {
    uint8_t magic[8];
    uint64_t pos = 0;
    int r = read_full(fp, magic, 8, &pos);
    if (r != 0 || memcmp(magic, PNX_MAGIC, 8) != 0) return E_BAD_MAGIC;

    int idat_run_open = 0;
    int ihdr_seen = 0;

    for (;;) {
        uint8_t hdr[8]; /* [len:u32_be][type:4] */
        r = read_full(fp, hdr, 8, &pos);
        if (r == 1) return E_TRUNCATED;      /* missing/partial chunk header */
        if (r < 0) return E_IO;

        uint32_t clen = rd_be32(hdr);
        char type[4];
        memcpy(type, hdr + 4, 4);
        uint64_t data_off = pos;             /* first data byte file offset */
        uint64_t chunk_idx = ++c->chunks;

        int is_ihdr = (memcmp(type, "IHDR", 4) == 0);
        int is_plte = (memcmp(type, "PLTE", 4) == 0);
        int is_trns = (memcmp(type, "tRNS", 4) == 0);
        int is_idat = (memcmp(type, "IDAT", 4) == 0);
        int is_iend = (memcmp(type, "IEND", 4) == 0);
        int is_meta = (memcmp(type, "meta", 4) == 0);

        uint32_t crc = crc32_update(0, (const uint8_t *)type, 4);
        uint8_t block[PNX_IO_BLOCK];
        uint8_t ihdr_raw[17];
        size_t ihdr_got = 0;
        uint8_t plte_cap[768];
        size_t plte_got = 0;
        uint8_t trns_cap[256];
        size_t trns_got = 0;
        uint8_t *meta_buf = NULL;
        size_t meta_got = 0;
        if (is_meta && clen <= PNX_MAX_META_BYTES) {
            meta_buf = (uint8_t *)malloc(clen ? (size_t)clen : 1);
            if (!meta_buf) return E_IO;
        }

        /* Stream chunk data through CRC and small capture buffers. */
        uint32_t rem = clen;
        while (rem > 0) {
            size_t want = (rem < PNX_IO_BLOCK) ? (size_t)rem : PNX_IO_BLOCK;
            r = read_full(fp, block, want, &pos);
            if (r == 1) { free(meta_buf); return E_TRUNCATED; }
            if (r < 0)  { free(meta_buf); return E_IO; }
            crc = crc32_update(crc, block, want);

            if (is_ihdr && ihdr_got < sizeof(ihdr_raw)) {
                size_t cp = want;
                if (ihdr_got + cp > sizeof(ihdr_raw)) cp = sizeof(ihdr_raw) - ihdr_got;
                memcpy(ihdr_raw + ihdr_got, block, cp);
                ihdr_got += cp;
            }
            if (is_plte && clen <= 768 && plte_got < clen) {
                size_t cp = want;
                if (plte_got + cp > clen) cp = clen - plte_got;
                memcpy(plte_cap + plte_got, block, cp);
                plte_got += cp;
            }
            if (is_trns && clen <= 256 && trns_got < clen) {
                size_t cp = want;
                if (trns_got + cp > clen) cp = clen - trns_got;
                memcpy(trns_cap + trns_got, block, cp);
                trns_got += cp;
            }
            if (is_meta && meta_buf) {
                size_t cp = want;
                if (meta_got + cp > clen) cp = clen - meta_got;
                memcpy(meta_buf + meta_got, block, cp);
                meta_got += cp;
            }
            rem -= (uint32_t)want;
        }

        uint8_t crcb[4];
        r = read_full(fp, crcb, 4, &pos);
        if (r == 1) { free(meta_buf); return E_TRUNCATED; }
        if (r < 0)  { free(meta_buf); return E_IO; }
        if (crc != rd_be32(crcb)) { free(meta_buf); return E_BAD_CRC; }

        /* The first chunk must be IHDR. */
        if (chunk_idx == 1 && !is_ihdr) { free(meta_buf); return E_BAD_CHUNK; }

        if (is_ihdr) {
            if (ihdr_seen) { free(meta_buf); return E_BAD_CHUNK; } /* unique */
            ihdr_seen = 1;
            if (clen != 17 || ihdr_got != 17) { free(meta_buf); return E_BAD_HEADER; }
            uint32_t w = rd_be32(ihdr_raw);
            uint32_t h = rd_be32(ihdr_raw + 4);
            uint8_t bd = ihdr_raw[8];
            uint8_t ct = ihdr_raw[9];
            if (bd != 8 || ihdr_raw[10] != 0 || ihdr_raw[11] != 0 ||
                ihdr_raw[12] != 0 || ihdr_raw[13] != 0 || ihdr_raw[14] != 0 ||
                ihdr_raw[15] != 0 || ihdr_raw[16] != 0) {
                free(meta_buf); return E_BAD_HEADER;
            }
            int bpp = bpp_for_color(ct);
            if (!bpp || w == 0 || h == 0) { free(meta_buf); return E_BAD_HEADER; }
            uint64_t stride64 = (uint64_t)w * (uint64_t)bpp;
            __uint128_t total128 = (__uint128_t)h * ((__uint128_t)1 + stride64);
            if (total128 > PNX_MAX_RAW_BYTES) { free(meta_buf); return E_BOMB_LIMIT; }
            c->w = w;
            c->h = h;
            c->ct = ct;
            c->bpp = (uint8_t)bpp;
            c->stride = (size_t)stride64;
            c->line_size = c->stride + 1;
            c->raw_expected = (size_t)total128;
        } else if (is_plte) {
            if (c->plte_len != 0) { free(meta_buf); return E_BAD_PLTE; }
            if (c->nseg != 0) { free(meta_buf); return E_BAD_PLTE; } /* after IDAT */
            if (c->ct == 0) { free(meta_buf); return E_BAD_PLTE; }
            if (clen < 3 || clen > 768 || (clen % 3u) != 0) { free(meta_buf); return E_BAD_PLTE; }
            memcpy(c->plte, plte_cap, clen);
            c->plte_len = clen;
            c->plte_entries = clen / 3u;
        } else if (is_trns) {
            if (c->trns_len != 0) { free(meta_buf); return E_BAD_TRNS; }
            if (c->nseg != 0) { free(meta_buf); return E_BAD_TRNS; } /* after IDAT */
            if (c->ct == 6) { free(meta_buf); return E_BAD_TRNS; }
            if (c->ct == 0) {
                if (clen != 2) { free(meta_buf); return E_BAD_TRNS; }
            } else if (c->ct == 2) {
                if (clen != 6) { free(meta_buf); return E_BAD_TRNS; }
            } else if (c->ct == 3) {
                if (c->plte_len == 0 || clen < 1 || clen > c->plte_entries) {
                    free(meta_buf); return E_BAD_TRNS;
                }
            } else {
                free(meta_buf); return E_BAD_TRNS;
            }
            memcpy(c->trns, trns_cap, clen);
            c->trns_len = clen;
        } else if (is_idat) {
            if (c->ct == 3 && c->plte_len == 0) { free(meta_buf); return E_BAD_PLTE; }
            if (c->nseg != 0 && !idat_run_open) { free(meta_buf); return E_BAD_CHUNK; }
            if (!seg_add(c, data_off, clen)) { free(meta_buf); return E_IO; }
            c->idat_chunks++;
            idat_run_open = 1;
        } else if (is_iend) {
            if (clen != 0) { free(meta_buf); return E_BAD_CHUNK; }
            free(meta_buf);
            break; /* IEND must be the last chunk; trailing bytes checked below */
        } else if (is_meta) {
            c->meta_count++;
            c->meta_total += (uint64_t)clen;
            if (c->meta_total > PNX_MAX_META_BYTES || clen > PNX_MAX_META_BYTES ||
                !meta_buf || !meta_payload_valid(meta_buf, clen)) {
                free(meta_buf); return E_BAD_CHUNK;
            }
            free(meta_buf);
            idat_run_open = 0; /* auxiliary chunk breaks IDAT consecutiveness */
        } else {
            free(meta_buf);
            if (!chunk_type_is_letters(type)) return E_BAD_CHUNK;
            if (type[0] >= 'A' && type[0] <= 'Z') return E_BAD_CHUNK; /* unknown critical */
            /* Unknown lowercase auxiliary: CRC already verified -> safe skip. */
            idat_run_open = 0;
        }
    }

    /* Any byte after IEND (including a partial/complete extra chunk) is trailing. */
    uint8_t tail[PNX_IO_BLOCK];
    for (;;) {
        size_t g = fread(tail, 1, sizeof(tail), fp);
        if (g == 0) {
            if (ferror(fp)) return E_IO;
            break;
        }
        return E_TRAILING_BYTES;
    }

    if (!ihdr_seen) return E_BAD_CHUNK;
    if (c->nseg == 0) return E_TRUNCATED;
    if (c->idat_total < 8) return E_TRUNCATED;
    if (c->ct == 3 && c->plte_len == 0) return E_BAD_PLTE;
    return PNX_OK;
}

/* ---- Pass 2: segment-spanning byte source + LSB-first bit reader ---- */

typedef struct {
    FILE *fp;
    const Container *c;
    size_t si;
    uint32_t seg_left;
    uint8_t buf[PNX_IO_BLOCK];
    size_t blen, bpos;
} Src;

static int src_init(Src *s, FILE *fp, const Container *c) {
    memset(s, 0, sizeof(*s));
    s->fp = fp;
    s->c = c;
    if (c->nseg > 0) {
        s->seg_left = c->seg_len[0];
        if (fseek(fp, (long)c->seg_off[0], SEEK_SET) != 0) return -1;
    }
    return 0;
}

PNX_HOT_INLINE int src_refill(Src *s) {
    while (s->bpos >= s->blen) {
        if (s->seg_left == 0) {
            s->si++;
            if (s->si >= s->c->nseg) return 1; /* end of concatenated IDAT */
            s->seg_left = s->c->seg_len[s->si];
            if (fseek(s->fp, (long)s->c->seg_off[s->si], SEEK_SET) != 0) return -1;
        }
        size_t want = (s->seg_left < PNX_IO_BLOCK) ? (size_t)s->seg_left : PNX_IO_BLOCK;
        size_t g = fread(s->buf, 1, want, s->fp);
        s->blen = g;
        s->bpos = 0;
        s->seg_left -= (uint32_t)g;
        if (g == 0) return ferror(s->fp) ? -1 : 1;
    }
    return 0;
}

PNX_HOT_INLINE int src_getc(Src *s, uint8_t *out) {
    if (s->bpos >= s->blen) {
        int r = src_refill(s);
        if (r != 0) return r;
    }
    *out = s->buf[s->bpos++];
    return 0;
}

/* Read one byte at a logical offset inside the concatenated IDAT payload. */
static int idat_peek_byte(const Container *c, FILE *fp, uint64_t off, uint8_t *out) {
    for (size_t i = 0; i < c->nseg; i++) {
        if (off < (uint64_t)c->seg_len[i]) {
            if (fseek(fp, (long)(c->seg_off[i] + off), SEEK_SET) != 0) return -1;
            if (fread(out, 1, 1, fp) != 1) return ferror(fp) ? -1 : 1;
            return 0;
        }
        off -= (uint64_t)c->seg_len[i];
    }
    return 1;
}

typedef struct {
    Src *src;
    uint64_t acc;
    int nbits;
    uint64_t bits_consumed;
} BitR;

PNX_HOT_INLINE int br_get(BitR *br, int nbits, uint32_t *out) {
    while (br->nbits < nbits) {
        uint8_t b;
        int r = src_getc(br->src, &b);
        if (r != 0) return r; /* 1 = truncated, -1 = IO */
        br->acc |= (uint64_t)b << br->nbits;
        br->nbits += 8;
    }
    uint32_t mask = (nbits == 32) ? 0xFFFFFFFFu : ((1u << nbits) - 1u);
    *out = (uint32_t)(br->acc & (uint64_t)mask);
    br->acc >>= nbits;
    br->nbits -= nbits;
    br->bits_consumed += (uint64_t)nbits;
    return 0;
}

/* ---- Scanline filter reconstruction, digest and dump sink ---- */

typedef struct {
    const Container *c;
    uint8_t *cur;   /* current line: filtered bytes arrive here, reconstructed in place */
    uint8_t *prev;  /* previous reconstructed line (zero for row 0) */
    uint8_t tag;
    size_t q;       /* 0 => next byte is the filter tag; else x = q-1 */
    uint64_t digest;
    FILE *dump;
} LineSink;

/* Route one decompressed raw-stream byte into the current scanline and apply
 * the active filter immediately (left/above samples are already reconstructed). */
PNX_HOT_INLINE PnxErr route_byte(LineSink *s, uint8_t v) {
    const Container *c = s->c;
    size_t stride = c->stride;
    size_t bpp = c->bpp;

    if (s->q == 0) {
        if (v > 4) return E_BAD_FILTER;
        s->tag = v;
        s->q = 1;
        return PNX_OK;
    }

    size_t x = s->q - 1;
    uint8_t f = v;
    uint8_t a = (x >= bpp) ? s->cur[x - bpp] : 0;
    uint8_t b = s->prev[x];
    uint8_t cc = (x >= bpp) ? s->prev[x - bpp] : 0;
    uint8_t recon;
        switch (s->tag) {
            case 0: recon = f; break;
            case 1: recon = (uint8_t)(f + a); break;                                   /* Sub */
            case 2: recon = (uint8_t)(f + b); break;                                   /* Up */
            case 3: recon = (uint8_t)(f + (uint8_t)(((unsigned)a + (unsigned)b) >> 1));
                    break;                                                             /* Average */
            case 4:
            default: recon = (uint8_t)(f + paeth_pred(a, b, cc)); break;              /* Paeth */
        }
    s->cur[x] = recon;

    if (c->ct == 3 && recon >= c->plte_entries) return E_BAD_INDEX;

    s->q++;
    if (s->q == c->line_size) {
        s->digest = fnv1a_update(s->digest, s->cur, stride);
        if (s->dump && fwrite(s->cur, 1, stride, s->dump) != stride) return E_IO;
        uint8_t *tmp = s->cur;
        s->cur = s->prev;
        s->prev = tmp;
        s->q = 0;
    }
    return PNX_OK;
}

typedef struct {
    uint32_t width, height, ct;
    uint64_t raw_bytes;
    uint64_t chunks, idat_chunks, meta_count;
    uint64_t digest;
} DecodeInfo;

static PnxErr decode_stream(FILE *fp, FILE *dump_fp, DecodeInfo *info) {
    Container c;
    memset(&c, 0, sizeof(c));
    PnxErr err = scan_container(fp, &c);
    if (err != PNX_OK) { container_free(&c); return err; }


    Src src;
    if (src_init(&src, fp, &c) != 0) { container_free(&c); return E_IO; }

    /* Inner 8-byte header: raw_len BE + flags=0 + 3 zero pad bytes. */
    uint8_t ih[8];
    for (int i = 0; i < 8; i++) {
        uint8_t b;
        int r = src_getc(&src, &b);
        if (r != 0) { container_free(&c); return r == 1 ? E_TRUNCATED : E_IO; }
        ih[i] = b;
    }
    uint32_t decl_raw = rd_be32(ih);
    if ((ih[4] | ih[5] | ih[6] | ih[7]) != 0) { container_free(&c); return E_BAD_HEADER; }
    if ((uint64_t)decl_raw != c.raw_expected) { container_free(&c); return E_BAD_HEADER; }

    uint8_t *buf_a = (uint8_t *)malloc(c.stride ? c.stride : 1);
    uint8_t *buf_b = (uint8_t *)calloc(c.stride ? c.stride : 1, 1);
    if (!buf_a || !buf_b) {
        free(buf_a); free(buf_b);
        container_free(&c);
        return E_IO;
    }

    BitR br;
    memset(&br, 0, sizeof(br));
    br.src = &src;

    LineSink sink;
    memset(&sink, 0, sizeof(sink));
    sink.c = &c;
    sink.cur = buf_a;
    sink.prev = buf_b; /* zeroed: first row's above/up samples are 0 */
    sink.digest = PNX_FNV_OFFSET;
    sink.dump = dump_fp;

    uint8_t ring[PNX_RING_SIZE]; /* sliding window for back-references */
    size_t out_pos = 0;

    while (out_pos < (size_t)decl_raw) {
        /* Consume control bit + the next 8 bits in one reservoir read.
         * Literal: bit0=0 and the byte is sym>>1.
         * Match:   bit0=1 and sym bits1..8 are the low 8 bits of dist-1;
         *          the remaining 7 dist bits + 8 len bits follow as 15 bits. */
        uint32_t sym = 0;
        int r = br_get(&br, 9, &sym);
        if (r != 0) { err = (r == 1) ? E_TRUNCATED : E_IO; goto done; }

        if ((sym & 1u) == 0) {
            uint8_t b = (uint8_t)(sym >> 1);
            ring[out_pos & (PNX_RING_SIZE - 1u)] = b;
            err = route_byte(&sink, b);
            if (err != PNX_OK) goto done;
            out_pos++;
        } else {
            uint32_t rest = 0;
            r = br_get(&br, 15, &rest);
            if (r != 0) { err = (r == 1) ? E_TRUNCATED : E_IO; goto done; }
            uint32_t dist_m1 = (sym >> 1) | ((rest & 0x7Fu) << 8);
            uint32_t len_m3 = rest >> 7;
            uint32_t dist = dist_m1 + 1u;   /* 1..32768 */
            uint32_t mlen = len_m3 + 3u;    /* 3..258 */

            if ((uint64_t)dist > (uint64_t)out_pos) { err = E_BAD_BITSTREAM; goto done; }
            if ((uint64_t)out_pos + (uint64_t)mlen > (uint64_t)decl_raw) {
                err = E_BAD_BITSTREAM; goto done;
            }
            for (uint32_t k = 0; k < mlen; k++) {
                uint8_t b = ring[(out_pos - (size_t)dist) & (PNX_RING_SIZE - 1u)];
                ring[out_pos & (PNX_RING_SIZE - 1u)] = b; /* byte-wise copy: overlap safe */
                err = route_byte(&sink, b);
                if (err != PNX_OK) goto done;
                out_pos++;
            }
        }
    }

    /* Tail discipline: zero padding bits only, no unconsumed bytes. */
    uint64_t consumed = br.bits_consumed;
    uint64_t bslen = c.idat_total - 8u;
    uint64_t used_bytes = (consumed + 7u) / 8u;
    if (bslen > used_bytes) { err = E_BAD_BITSTREAM; goto done; }
    if ((consumed & 7u) != 0) {
        uint8_t pad_byte = 0;
        int pr = idat_peek_byte(&c, fp, 8u + (consumed / 8u), &pad_byte);
        if (pr != 0) { err = (pr == 1) ? E_TRUNCATED : E_IO; goto done; }
        uint8_t pad_mask = (uint8_t)(0xFFu << (consumed & 7u));
        if ((pad_byte & pad_mask) != 0) { err = E_BAD_BITSTREAM; goto done; }
    }
    if (sink.q != 0) { err = E_BAD_BITSTREAM; goto done; }

    info->width = c.w;
    info->height = c.h;
    info->ct = c.ct;
    info->raw_bytes = (uint64_t)c.h * c.stride;
    info->chunks = c.chunks;
    info->idat_chunks = c.idat_chunks;
    info->meta_count = c.meta_count;
    info->digest = sink.digest;
    err = PNX_OK;

done:
    free(buf_a);
    free(buf_b);
    container_free(&c);
    return err;
}

static void print_decode_ok(const DecodeInfo *i) {
    printf("{\"ok\":true,\"width\":%" PRIu32 ",\"height\":%" PRIu32 ",\"color_type\":%u,"
           "\"raw_bytes\":%" PRIu64 ",\"chunks\":%" PRIu64 ",\"idat_chunks\":%" PRIu64 ","
           "\"meta_count\":%" PRIu64 ",\"pixel_digest\":\"%016" PRIx64 "\"}\n",
           i->width, i->height, (unsigned)i->ct, i->raw_bytes,
           i->chunks, i->idat_chunks, i->meta_count, i->digest);
}

static void print_decode_err(PnxErr e) {
    printf("{\"ok\":false,\"error\":\"%s\"}\n", pnx_err_name(e));
}

static uint8_t *read_entire_file(const char *path, size_t *out_len) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    rewind(fp);
    if (sz < 0) { fclose(fp); return NULL; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz + 1);
    if (!buf) { fclose(fp); return NULL; }
    size_t got = sz ? fread(buf, 1, (size_t)sz, fp) : 0;
    fclose(fp);
    if (got != (size_t)sz) { free(buf); return NULL; }
    *out_len = (size_t)sz;
    return buf;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int run_bench(uint32_t bytes_arg) {
    uint32_t target = bytes_arg ? bytes_arg : (32u * 1024u * 1024u);
    const uint32_t w = 1024;
    uint32_t h = target / (w * 4u); /* RGBA, 4 bytes/pixel */
    if (h == 0) h = 1;
    const char *path = "bench_tmp.pnx";

    PatternRowCtx pctx;
    pctx.w = w;
    pctx.bpp = 4;
    if (!encode_stream(w, h, 6, NULL, 0, path, pattern_row_provider, &pctx)) {
        fprintf(stderr, "bench: encode failed\n");
        return 1;
    }

    FILE *fp = fopen(path, "rb");
    if (!fp) { perror("bench open"); remove(path); return 1; }

    enum { BENCH_RUNS = 3 };
    DecodeInfo info;
    PnxErr e = PNX_OK;
    double t0 = now_sec();
    for (int r = 0; r < BENCH_RUNS; r++) {
        rewind(fp);
        e = decode_stream(fp, NULL, &info);
        if (e != PNX_OK) break;
    }
    double dt = now_sec() - t0;
    fclose(fp);
    remove(path);

    if (e != PNX_OK) {
        print_decode_err(e);
        return 1;
    }

    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    double raw_mib = (double)((uint64_t)w * h * 4) / (1024.0 * 1024.0);
    double mb_s = (dt > 1e-9) ? ((double)BENCH_RUNS * raw_mib / dt) : 9999.0;
    printf("{\"ok\":true,\"raw_bytes\":%" PRIu64 ",\"seconds\":%.4f,\"mb_s\":%.2f,"
           "\"max_rss\":%ld,\"runs\":%d}\n",
           (uint64_t)w * h * 4, dt, mb_s, (long)ru.ru_maxrss, BENCH_RUNS);
    return 0;
}

int main(int argc, char **argv) {
    crc32_init();
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        uint32_t bytes = 0;
        if (argc >= 4 && strcmp(argv[2], "--bytes") == 0)
            bytes = (uint32_t)strtoul(argv[3], NULL, 10);
        return run_bench(bytes);
    }
    if (strcmp(argv[1], "encode") == 0 && argc >= 7) {
        uint32_t w = (uint32_t)strtoul(argv[2], NULL, 10);
        uint32_t h = (uint32_t)strtoul(argv[3], NULL, 10);
        uint8_t ct = (uint8_t)strtoul(argv[4], NULL, 10);
        size_t plen = 0;
        uint8_t *px = read_entire_file(argv[5], &plen);
        if (!px) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
        uint8_t *plte = NULL;
        size_t plte_len = 0;
        if (argc >= 9 && strcmp(argv[7], "--plte") == 0)
            plte = read_entire_file(argv[8], &plte_len);
        int ok = encode_raw(w, h, ct, px, plen, plte, (uint32_t)plte_len, argv[6]);
        free(px);
        free(plte);
        if (!ok) { printf("{\"ok\":false,\"error\":\"BAD_HEADER\"}\n"); return 1; }
        printf("{\"ok\":true,\"width\":%u,\"height\":%u,\"color_type\":%u}\n", w, h, ct);
        return 0;
    }
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) {
        const char *dump = (argc >= 5 && strcmp(argv[3], "--dump") == 0) ? argv[4] : NULL;
        FILE *fp = fopen(argv[2], "rb");
        if (!fp) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
        FILE *dfp = dump ? fopen(dump, "wb") : NULL;
        if (dump && !dfp) {
            fclose(fp);
            printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
            return 1;
        }
        DecodeInfo info;
        PnxErr e = decode_stream(fp, dfp, &info);
        if (dfp) fclose(dfp);
        fclose(fp);
        if (e == PNX_OK) {
            print_decode_ok(&info);
            return 0;
        }
        print_decode_err(e);
        return 1;
    }
    return 2;
}
