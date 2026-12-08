#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

/* ---------------- constants / format limits ---------------- */

#define TYPE_INT64    0u
#define TYPE_STR_DICT 1u
#define CODEC_PLAIN    0u
#define CODEC_RLE_BP   1u
#define CODEC_DELTA_ZZ 2u
#define CODEC_DICT_RLE 3u

#define HDR_LEN        20u
#define COLHDR_LEN     7u
#define MAX_COLS       64u
#define MAX_ROWS       2000000u
#define MAX_HINT       67108864u          /* 64 MiB */
#define MAX_EXPAND     67108864ull        /* 64 MiB logical expansion */
#define MAX_DICT_SZ    65536u
#define MAX_DICT_BYTES 16777216u          /* 16 MiB */
#define MAX_FRAME      (72u * 1024u * 1024u)

typedef enum {
    ERR_OK = 0,
    ERR_BAD_ARGS,
    ERR_BAD_MAGIC,
    ERR_BAD_VERSION,
    ERR_BAD_FLAGS,
    ERR_BAD_CRC,
    ERR_TRUNCATED,
    ERR_TRAILING_BYTES,
    ERR_BAD_LIMIT,
    ERR_BAD_CODEC,
    ERR_BAD_BITMAP,
    ERR_BAD_VARINT,
    ERR_BAD_BITWIDTH,
    ERR_BAD_DICT_INDEX,
    ERR_BAD_UTF8,
    ERR_BAD_STREAM
} ErrCode;

static const char *err_name(ErrCode e) {
    switch (e) {
        case ERR_BAD_ARGS:       return "BAD_ARGS";
        case ERR_BAD_MAGIC:      return "BAD_MAGIC";
        case ERR_BAD_VERSION:    return "BAD_VERSION";
        case ERR_BAD_FLAGS:      return "BAD_FLAGS";
        case ERR_BAD_CRC:        return "BAD_CRC";
        case ERR_TRUNCATED:      return "TRUNCATED";
        case ERR_TRAILING_BYTES: return "TRAILING_BYTES";
        case ERR_BAD_LIMIT:      return "BAD_LIMIT";
        case ERR_BAD_CODEC:      return "BAD_CODEC";
        case ERR_BAD_BITMAP:     return "BAD_BITMAP";
        case ERR_BAD_VARINT:     return "BAD_VARINT";
        case ERR_BAD_BITWIDTH:   return "BAD_BITWIDTH";
        case ERR_BAD_DICT_INDEX: return "BAD_DICT_INDEX";
        case ERR_BAD_UTF8:       return "BAD_UTF8";
        case ERR_BAD_STREAM:     return "BAD_STREAM";
        default:                 return "BAD_STREAM";
    }
}

static void emit_error(ErrCode e) { printf("{\"error\":\"%s\"}\n", err_name(e)); }

/* ---------------- allocation helpers ---------------- */

static void *xmalloc(size_t n, ErrCode *err) {
    if (n == 0) n = 1;
    void *p = malloc(n);
    if (!p) *err = ERR_BAD_LIMIT;
    return p;
}

static bool mul_overflow(size_t a, size_t b, size_t *out) {
    if (a != 0 && b > ((size_t)-1) / a) return true;
    *out = a * b;
    return false;
}

static uint8_t bits_need(uint64_t m) {
    uint8_t b = 0;
    while (m) { m >>= 1; b++; }
    return b;
}

/* ---------------- crc32 ---------------- */

static uint32_t crc32_table[256];
static bool crc32_ready = false;

static void init_crc32(void) {
    if (crc32_ready) return;
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int j = 0; j < 8; ++j)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc32_table[i] = c;
    }
    crc32_ready = true;
}

static uint32_t calc_crc32(const uint8_t *data, size_t len) {
    init_crc32();
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i)
        c = crc32_table[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

/* ---------------- little-endian readers/writers ---------------- */

static uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}
static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t rd_u64(const uint8_t *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= ((uint64_t)p[i]) << (i * 8);
    return v;
}
static void wr_u16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr_u32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; ++i) p[i] = (uint8_t)(v >> (i * 8)); }
static void wr_u64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; ++i) p[i] = (uint8_t)(v >> (i * 8)); }

/* ---------------- FNV-1a (64 bit) ---------------- */

#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME  1099511628211ULL

static uint64_t fnv_bytes(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= FNV_PRIME; }
    return h;
}
static uint64_t fnv_byte(uint64_t h, uint8_t b) { h ^= b; return h * FNV_PRIME; }
static uint64_t fnv_u32(uint64_t h, uint32_t v) {
    uint8_t b[4]; wr_u32(b, v); return fnv_bytes(h, b, 4);
}
static uint64_t fnv_u64(uint64_t h, uint64_t v) {
    uint8_t b[8]; wr_u64(b, v); return fnv_bytes(h, b, 8);
}

/* ---------------- bounded reader ---------------- */

typedef struct {
    const uint8_t *base;
    size_t len;
    size_t pos;
} Reader;

static bool r_ok(const Reader *r, size_t need) { return need <= r->len - r->pos; }

static bool r_need(Reader *r, size_t need, ErrCode *err) {
    if (*err != ERR_OK) return false;
    if (!r_ok(r, need)) { *err = ERR_TRUNCATED; return false; }
    return true;
}

static const uint8_t *r_take(Reader *r, size_t n, ErrCode *err) {
    if (!r_need(r, n, err)) return NULL;
    const uint8_t *p = r->base + r->pos;
    r->pos += n;
    return p;
}

static bool r_u8(Reader *r, uint8_t *out, ErrCode *err) {
    const uint8_t *p = r_take(r, 1, err);
    if (!p) return false;
    *out = *p;
    return true;
}

static bool r_u64(Reader *r, uint64_t *out, ErrCode *err) {
    const uint8_t *p = r_take(r, 8, err);
    if (!p) return false;
    *out = rd_u64(p);
    return true;
}

/* Canonical ULEB128: max 10 bytes, 10th byte may carry at most 1 bit. */
static bool r_uleb(Reader *r, uint64_t *out, ErrCode *err) {
    if (*err != ERR_OK) return false;
    uint64_t v = 0;
    for (int i = 0; i < 10; ++i) {
        uint8_t b;
        if (!r_u8(r, &b, err)) return false;
        if (i == 9 && (b & 0x7Eu) != 0u) { *err = ERR_BAD_VARINT; return false; }
        v |= ((uint64_t)(b & 0x7Fu)) << (i * 7);
        if ((b & 0x80u) == 0u) { *out = v; return true; }
    }
    *err = ERR_BAD_VARINT;
    return false;
}

static uint64_t zz_enc(int64_t v) { return ((uint64_t)v << 1) ^ (uint64_t)(v >> 63); }
static int64_t zz_dec(uint64_t z) { return (int64_t)((z >> 1) ^ (0ULL - (z & 1u))); }

/* ---------------- strict UTF-8 validation (RFC 3629, scalar values) ---------------- */

static bool utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80u) { i++; continue; }                 /* ASCII */
        uint32_t cp;
        size_t extra;
        if ((c & 0xE0u) == 0xC0u) {
            if (c < 0xC2u) return false;                 /* overlong 2-byte (C0/C1) */
            cp = c & 0x1Fu; extra = 1;
        } else if ((c & 0xF0u) == 0xE0u) {
            cp = c & 0x0Fu; extra = 2;
        } else if ((c & 0xF8u) == 0xF0u) {
            if (c > 0xF4u) return false;                 /* > U+10FFFF */
            cp = c & 0x07u; extra = 3;
        } else {
            return false;                                /* stray continuation / FE/FF */
        }
        if (i + 1u + extra > n) return false;
        for (size_t k = 1; k <= extra; ++k) {
            uint8_t cc = s[i + k];
            if ((cc & 0xC0u) != 0x80u) return false;
            cp = (cp << 6) | (cc & 0x3Fu);
        }
        /* lead-byte specific range anchors (cover overlong / out-of-range) */
        if (s[i] == 0xE0u && cp < 0x2000u) return false;
        if (s[i] == 0xEDu && cp > 0xD7FFu) return false;  /* surrogates */
        if (s[i] == 0xF0u && cp < 0x10000u) return false;
        if (s[i] == 0xF4u && cp > 0x10FFFFu) return false;
        if (cp > 0x10FFFFu) return false;
        i += 1 + extra;
    }
    return true;
}

/* ---------------- dynamic byte buffer (encoder side) ---------------- */

typedef struct { uint8_t *data; size_t len, cap; } ByteBuf;

static int bb_reserve(ByteBuf *b, size_t n) {
    if (b->data && b->len + n <= b->cap) return 0;
    size_t nc = b->cap ? b->cap * 2u : 4096u;
    if (nc < b->len + n) nc = b->len + n;
    uint8_t *p = (uint8_t *)realloc(b->data, nc);
    if (!p) return -1;
    b->data = p; b->cap = nc;
    return 0;
}
static int bb_push(ByteBuf *b, const void *src, size_t n) {
    if (n == 0) return 0;
    if (bb_reserve(b, n)) return -1;
    memcpy(b->data + b->len, src, n);
    b->len += n;
    return 0;
}
static int bb_u8(ByteBuf *b, uint8_t v) { return bb_push(b, &v, 1); }
static int bb_uleb(ByteBuf *b, uint64_t v) {
    do {
        uint8_t c = (uint8_t)(v & 0x7Fu);
        v >>= 7;
        if (v) c |= 0x80u;
        if (bb_u8(b, c)) return -1;
    } while (v);
    return 0;
}

/* ---------------- file IO ---------------- */

static uint8_t *read_all(const char *path, size_t *out_len, ErrCode *err) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { *err = ERR_BAD_ARGS; return NULL; }
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); *err = ERR_BAD_ARGS; return NULL; }
    long sz = ftell(fp);
    if (sz < 0) { fclose(fp); *err = ERR_BAD_LIMIT; return NULL; }
    if ((size_t)sz > MAX_FRAME) { fclose(fp); *err = ERR_BAD_LIMIT; return NULL; }
    rewind(fp);
    size_t n = (size_t)sz;
    uint8_t *buf = (uint8_t *)xmalloc(n ? n : 1, err);
    if (!buf) { fclose(fp); return NULL; }
    if (n && fread(buf, 1, n, fp) != n) {
        free(buf); fclose(fp); *err = ERR_TRUNCATED; return NULL;
    }
    fclose(fp);
    *out_len = n;
    return buf;
}

/* ---------------- dump-side column storage ---------------- */

typedef struct {
    const uint8_t *ptr;   /* zero-copy pointer into the input frame */
    uint32_t len;
} DictEntry;

typedef struct {
    uint8_t ctype, codec, has_nulls;
    const uint8_t *bm;    /* points into input frame, or NULL */
    uint32_t nn;          /* non-null items actually stored */
    int64_t *ivals;       /* INT64 columns: nn entries */
    uint16_t *sidx;       /* STRING columns: nn dict indices */
    DictEntry *dict;      /* STRING columns: dsz entries */
    uint32_t dsz;
} WorkCol;

static bool bm_get(const uint8_t *bm, uint32_t r) {
    return (bm[r >> 3] & (uint8_t)(1u << (r & 7u))) != 0u;
}

/* ---------------- RLE / bit-packed stream decoding ---------------- */

typedef struct {
    Reader r;
    size_t blk_start, blk_end;
    uint32_t nn;          /* non-null items expected */
    uint8_t bw;
    uint64_t base;
    bool is_dict;
    uint32_t dsz;
    const DictEntry *dict;
    WorkCol *wc;          /* non-NULL in dump mode */
    uint64_t *hash;
    const uint8_t *bm;
    uint32_t nrows;
    uint64_t nulls;
} StreamDec;

static bool seg_room(StreamDec *sd, size_t nbytes, ErrCode *err) {
    if (sd->r.pos > sd->blk_end || nbytes > sd->blk_end - sd->r.pos) {
        *err = ERR_TRUNCATED;
        return false;
    }
    return r_need(&sd->r, nbytes, err);
}

static bool emit_null(StreamDec *sd) {
    *sd->hash = fnv_byte(*sd->hash, 0x00u);
    sd->nulls++;
    return true;
}

static bool emit_int(StreamDec *sd, int64_t value, ErrCode *err) {
    *sd->hash = fnv_byte(*sd->hash, 0x01u);
    *sd->hash = fnv_u64(*sd->hash, (uint64_t)value);
    if (sd->wc) {
        uint32_t slot = sd->wc->nn;
        if (slot >= sd->nrows) { *err = ERR_BAD_STREAM; return false; }
        sd->wc->ivals[slot] = value;
        sd->wc->nn = slot + 1u;
    }
    return true;
}

static bool emit_idx(StreamDec *sd, const DictEntry *dict, uint32_t idx, ErrCode *err) {
    if (idx >= sd->dsz) { *err = ERR_BAD_DICT_INDEX; return false; }
    const DictEntry *e = &dict[idx];
    *sd->hash = fnv_byte(*sd->hash, 0x02u);
    *sd->hash = fnv_u32(*sd->hash, e->len);
    *sd->hash = fnv_bytes(*sd->hash, e->ptr, e->len);
    if (sd->wc) {
        uint32_t slot = sd->wc->nn;
        if (slot >= sd->nrows) { *err = ERR_BAD_STREAM; return false; }
        sd->wc->sidx[slot] = (uint16_t)idx;
        sd->wc->nn = slot + 1u;
    }
    return true;
}

/*
 * Bitmap-aware row walk.  For a non-null emission, first consume all
 * preceding null rows (and hash them).  Returns false if the bitmap runs
 * out of non-null rows before the stream does.
 */
static bool advance_row(StreamDec *sd, uint32_t *row, bool non_null, ErrCode *err) {
    if (sd->bm) {
        while (*row < sd->nrows && bm_get(sd->bm, *row) != non_null) {
            if (non_null) {
                if (!emit_null(sd)) { *err = ERR_BAD_STREAM; return false; }
            }
            (*row)++;
        }
        if (non_null && (*row >= sd->nrows || !bm_get(sd->bm, *row))) {
            *err = ERR_BAD_STREAM;
            return false;
        }
    }
    if (non_null) (*row)++;
    return true;
}

/* Fast bit reader over a bounded packed region using a sliding 64-bit window. */
typedef struct {
    const uint8_t *p;
    size_t nbytes;
    size_t byte_pos;
    uint64_t window;
    unsigned bits;
} BitWin;

static bool bw_refill(BitWin *w, ErrCode *err) {
    while (w->bits <= 56u) {
        if (w->byte_pos >= w->nbytes) {
            if (w->bits == 0u) { *err = ERR_TRUNCATED; return false; }
            break;
        }
        w->window |= ((uint64_t)w->p[w->byte_pos++]) << w->bits;
        w->bits += 8u;
    }
    return true;
}

static bool bw_take(BitWin *w, uint8_t bw, uint64_t *out, ErrCode *err) {
    if (bw == 0u) { *out = 0; return true; }
    if (w->bits < bw && !bw_refill(w, err)) return false;
    if (w->bits < bw) { *err = ERR_TRUNCATED; return false; }
    uint64_t mask = (bw == 64u) ? UINT64_MAX : ((UINT64_C(1) << bw) - 1u);
    *out = w->window & mask;
    w->window = (bw == 64u) ? 0u : (w->window >> bw);
    w->bits -= bw;
    return true;
}

static bool decode_rle_bp(StreamDec *sd, ErrCode *err) {
    uint8_t byte_w = (uint8_t)((sd->bw + 7u) / 8u);
    uint32_t need = sd->nn;
    uint32_t got = 0;
    uint32_t row = 0;
    while (got < need) {
        uint64_t hdr;
        if (!r_uleb(&sd->r, &hdr, err)) return false;
        if (hdr < 2u) { *err = ERR_BAD_STREAM; return false; }   /* count/groups >= 1 */
        uint32_t units = (uint32_t)(hdr >> 1);
        if ((hdr & 1u) == 0u) {
            /* ---- RLE segment ---- */
            if (units > need - got) { *err = ERR_BAD_STREAM; return false; }
            if (!seg_room(sd, byte_w, err)) return false;
            uint64_t raw = 0;
            for (uint8_t i = 0; i < byte_w; ++i)
                raw |= ((uint64_t)sd->r.base[sd->r.pos + i]) << (i * 8);
            sd->r.pos += byte_w;
            if (sd->bw < 64u) {
                uint64_t mask = (sd->bw == 0u) ? 0u : ((UINT64_C(1) << sd->bw) - 1u);
                if (raw & ~mask) { *err = ERR_BAD_STREAM; return false; }
            }
            if (sd->is_dict) {
                if (raw >= sd->dsz) { *err = ERR_BAD_DICT_INDEX; return false; }
                for (uint32_t k = 0; k < units; ++k) {
                    if (!advance_row(sd, &row, true, err)) return false;
                    if (!emit_idx(sd, sd->dict, (uint32_t)raw, err)) return false;
                    got++;
                }
            } else {
                int64_t val = (int64_t)(sd->base + raw);
                for (uint32_t k = 0; k < units; ++k) {
                    if (!advance_row(sd, &row, true, err)) return false;
                    if (!emit_int(sd, val, err)) return false;
                    got++;
                }
            }
        } else {
            /* ---- bit-packed segment: groups of 8 ---- */
            uint64_t total_slots = (uint64_t)units * 8u;
            size_t nbytes = (size_t)units * (size_t)sd->bw;
            if (!seg_room(sd, nbytes, err)) return false;
            if (total_slots > (uint64_t)(need - got) + 7u) { *err = ERR_BAD_STREAM; return false; }
            const uint8_t *p = sd->r.base + sd->r.pos;
            sd->r.pos += nbytes;
            BitWin win = { p, nbytes, 0, 0, 0 };
            for (uint32_t s = 0; s < (uint32_t)total_slots; ++s) {
                uint64_t v;
                if (!bw_take(&win, sd->bw, &v, err)) return false;
                if (got < need) {
                    if (!advance_row(sd, &row, true, err)) return false;
                    if (sd->is_dict) {
                        if (!emit_idx(sd, sd->dict, (uint32_t)v, err)) return false;
                    } else {
                        if (!emit_int(sd, (int64_t)(sd->base + v), err)) return false;
                    }
                    got++;
                } else if (v != 0u) {
                    *err = ERR_BAD_STREAM; return false;     /* tail padding must be zero */
                }
            }
        }
    }
    /* consume trailing null rows */
    if (sd->bm) {
        while (row < sd->nrows) {
            if (bm_get(sd->bm, row)) { *err = ERR_BAD_STREAM; return false; }
            if (!emit_null(sd)) { *err = ERR_BAD_STREAM; return false; }
            row++;
        }
    } else if (row != sd->nrows) {
        *err = ERR_BAD_STREAM;
        return false;
    }
    return true;
}

/* ---------------- frame decode ---------------- */

static bool parse_bitmap(Reader *r, uint32_t nrows, const uint8_t **out_bm,
                         uint32_t *out_nn, ErrCode *err) {
    size_t bmb = ((size_t)nrows + 7u) / 8u;
    const uint8_t *bm = r_take(r, bmb, err);
    if (!bm) return false;
    uint32_t nn = 0;
    for (uint32_t i = 0; i < nrows; ++i)
        if (bm_get(bm, i)) nn++;
    if (nrows & 7u) {
        uint8_t last = bm[bmb - 1u];
        unsigned pad = 8u - (unsigned)(nrows & 7u);
        if ((last >> (8u - pad)) != 0u) { *err = ERR_BAD_BITMAP; return false; }
    }
    *out_bm = bm;
    *out_nn = nn;
    return true;
}

static int decode_frame(const uint8_t *buf, size_t len, const char *dump_path,
                        uint64_t *out_ck, uint64_t *out_nulls, bool quiet) {
    ErrCode err = ERR_OK;
    if (len < 4u || memcmp(buf, "CFR1", 4) != 0) { if (!quiet) emit_error(ERR_BAD_MAGIC); return 1; }
    if (len < HDR_LEN) { if (!quiet) emit_error(ERR_TRUNCATED); return 1; }
    uint8_t version = buf[4];
    uint8_t flags = buf[5];
    if (version != 1u) { if (!quiet) emit_error(ERR_BAD_VERSION); return 1; }
    if (flags & 0xFEu) { if (!quiet) emit_error(ERR_BAD_FLAGS); return 1; }
    uint16_t ncols = rd_u16(buf + 6);
    uint32_t nrows = rd_u32(buf + 8);
    uint32_t hint = rd_u32(buf + 12);
    uint32_t payload_len = rd_u32(buf + 16);
    if (ncols < 1u || ncols > MAX_COLS) { if (!quiet) emit_error(ERR_BAD_LIMIT); return 1; }
    if (nrows > MAX_ROWS) { if (!quiet) emit_error(ERR_BAD_LIMIT); return 1; }
    if (hint > MAX_HINT) { if (!quiet) emit_error(ERR_BAD_LIMIT); return 1; }
    size_t crc_tail = (flags & 1u) ? 4u : 0u;
    size_t expect = (size_t)HDR_LEN + (size_t)payload_len + crc_tail;
    if (expect < HDR_LEN || expect > MAX_FRAME) { if (!quiet) emit_error(ERR_BAD_LIMIT); return 1; }
    if (len != expect) {
        if (!quiet) emit_error(len < expect ? ERR_TRUNCATED : ERR_TRAILING_BYTES);
        return 1;
    }
    if (flags & 1u) {
        uint32_t want = rd_u32(buf + len - 4u);
        if (calc_crc32(buf, len - 4u) != want) { if (!quiet) emit_error(ERR_BAD_CRC); return 1; }
    }

    bool dump_mode = (dump_path != NULL);
    WorkCol *cols = NULL;
    if (dump_mode) {
        cols = (WorkCol *)xmalloc((size_t)ncols * sizeof(WorkCol), &err);
        if (!cols) { if (!quiet) emit_error(err); return 1; }
        memset(cols, 0, (size_t)ncols * sizeof(WorkCol));
    }

    Reader r = { buf, len, HDR_LEN };
    size_t payload_end = (size_t)HDR_LEN + (size_t)payload_len;
    uint64_t h = FNV_OFFSET;
    uint64_t nulls = 0;
    uint64_t expanded = 0;

    for (uint16_t ci = 0; ci < ncols && err == ERR_OK; ++ci) {
        size_t col_start = r.pos;
        const uint8_t *ch = r_take(&r, COLHDR_LEN, &err);
        if (!ch) break;
        uint8_t ctype = ch[0], codec = ch[1], has_nulls = ch[2];
        uint32_t block_len = rd_u32(ch + 3);
        if (has_nulls > 1u) { err = ERR_BAD_BITMAP; break; }
        if (ctype == TYPE_INT64) {
            if (codec > CODEC_DELTA_ZZ) { err = ERR_BAD_CODEC; break; }
        } else if (ctype == TYPE_STR_DICT) {
            if (codec != CODEC_DICT_RLE) { err = ERR_BAD_CODEC; break; }
        } else {
            err = ERR_BAD_CODEC; break;
        }
        size_t blk_end = col_start + COLHDR_LEN + (size_t)block_len;
        if (blk_end < col_start || blk_end > payload_end) { err = ERR_TRUNCATED; break; }

        const uint8_t *bm = NULL;
        uint32_t nn = nrows;
        if (has_nulls) {
            if (!parse_bitmap(&r, nrows, &bm, &nn, &err)) break;
        }

        WorkCol *wc = NULL;
        if (dump_mode) {
            wc = &cols[ci];
            wc->ctype = ctype; wc->codec = codec; wc->has_nulls = has_nulls;
            wc->bm = bm; wc->nn = 0;
            size_t bytes;
            if (ctype == TYPE_INT64) {
                if (mul_overflow((size_t)nn, sizeof(int64_t), &bytes)) { err = ERR_BAD_LIMIT; break; }
                wc->ivals = (int64_t *)xmalloc(bytes, &err);
            } else {
                if (mul_overflow((size_t)nn, sizeof(uint16_t), &bytes)) { err = ERR_BAD_LIMIT; break; }
                wc->sidx = (uint16_t *)xmalloc(bytes, &err);
            }
            if (err != ERR_OK) break;
        }

        if (ctype == TYPE_INT64 && codec == CODEC_PLAIN) {
            size_t need8;
            if (mul_overflow((size_t)nn, 8u, &need8)) { err = ERR_BAD_LIMIT; break; }
            const uint8_t *p = r_take(&r, need8, &err);
            if (!p) break;
            uint32_t k = 0;
            for (uint32_t row = 0; row < nrows; ++row) {
                if (has_nulls && !bm_get(bm, row)) {
                    h = fnv_byte(h, 0x00u);
                } else {
                    int64_t v = (int64_t)rd_u64(p + (size_t)k * 8u);
                    h = fnv_byte(h, 0x01u); h = fnv_u64(h, (uint64_t)v);
                    if (wc) wc->ivals[wc->nn++] = v;
                    k++;
                }
            }
            if (k != nn) { err = ERR_BAD_STREAM; break; }
            expanded += (uint64_t)nn * 8u;
        } else if (ctype == TYPE_INT64 && codec == CODEC_DELTA_ZZ) {
            uint64_t acc = 0;
            uint32_t k = 0;
            for (uint32_t row = 0; row < nrows; ++row) {
                if (has_nulls && !bm_get(bm, row)) {
                    h = fnv_byte(h, 0x00u);
                    continue;
                }
                uint64_t z;
                if (!r_uleb(&r, &z, &err)) break;
                int64_t d = zz_dec(z);
                acc = (k == 0u) ? (uint64_t)d : (acc + (uint64_t)d);
                h = fnv_byte(h, 0x01u); h = fnv_u64(h, acc);
                if (wc) wc->ivals[wc->nn++] = (int64_t)acc;
                k++;
            }
            if (err != ERR_OK) break;
            if (k != nn) { err = ERR_BAD_STREAM; break; }
            if (r.pos > blk_end) { err = ERR_TRUNCATED; break; }
            expanded += (uint64_t)nn * 8u;
        } else {
            /* CODEC_RLE_BP (int) or CODEC_DICT_RLE (string) */
            bool is_dict = (codec == CODEC_DICT_RLE);
            uint32_t dsz = 0;
            DictEntry *dict = NULL;
            uint64_t dict_bytes = 0;
            if (is_dict) {
                uint64_t dsz64;
                if (!r_uleb(&r, &dsz64, &err)) break;
                if (dsz64 > MAX_DICT_SZ) { err = ERR_BAD_LIMIT; break; }
                dsz = (uint32_t)dsz64;
                size_t ab;
                if (mul_overflow((size_t)dsz, sizeof(DictEntry), &ab)) { err = ERR_BAD_LIMIT; break; }
                dict = (DictEntry *)xmalloc(ab, &err);
                if (err != ERR_OK) break;
                for (uint32_t di = 0; di < dsz; ++di) {
                    uint64_t sl64;
                    if (!r_uleb(&r, &sl64, &err)) break;
                    if (sl64 > 65536u) { err = ERR_BAD_LIMIT; break; }
                    uint32_t sl = (uint32_t)sl64;
                    if (r.pos > blk_end || blk_end - r.pos < sl) { err = ERR_TRUNCATED; break; }
                    const uint8_t *sp = buf + r.pos;
                    if (!utf8_valid(sp, sl)) { err = ERR_BAD_UTF8; break; }
                    dict[di].ptr = sp; dict[di].len = sl;
                    r.pos += sl;
                    dict_bytes += sl;
                    if (dict_bytes > MAX_DICT_BYTES) { err = ERR_BAD_LIMIT; break; }
                }
                if (err != ERR_OK) { free(dict); break; }
                if (wc) { wc->dict = dict; wc->dsz = dsz; }
            }
            uint8_t bw;
            if (!r_u8(&r, &bw, &err)) { free(dict); break; }
            if (is_dict) {
                if (bw > 16u) { err = ERR_BAD_BITWIDTH; free(dict); break; }
                if (dsz == 0u && nn > 0u) { err = ERR_BAD_STREAM; free(dict); break; }
                if (dsz > 1u && bw < bits_need((uint64_t)dsz - 1u)) {
                    err = ERR_BAD_BITWIDTH; free(dict); break;
                }
            } else if (bw > 64u) {
                err = ERR_BAD_BITWIDTH; free(dict); break;
            }
            uint64_t base = 0;
            if (!is_dict) {
                if (!r_u64(&r, &base, &err)) { free(dict); break; }
            }
            StreamDec sd;
            sd.r = r; sd.blk_start = col_start; sd.blk_end = blk_end;
            sd.nn = nn; sd.bw = bw; sd.base = base;
            sd.is_dict = is_dict; sd.dsz = dsz; sd.dict = dict;
            sd.wc = wc; sd.hash = &h; sd.bm = bm; sd.nrows = nrows;
            sd.nulls = 0;
            bool ok = decode_rle_bp(&sd, &err);
            r.pos = sd.r.pos;
            if (!ok) { free(is_dict && !wc ? dict : NULL); break; }
            if (r.pos != blk_end) {
                err = (r.pos < blk_end) ? ERR_TRAILING_BYTES : ERR_TRUNCATED;
                free(is_dict && !wc ? dict : NULL);
                break;
            }
            if (is_dict && !wc) free(dict);
            expanded += is_dict ? dict_bytes + (uint64_t)nn * 4u : (uint64_t)nn * 8u;
        }
        if (expanded > MAX_EXPAND) { err = ERR_BAD_LIMIT; break; }
        nulls += (uint64_t)(nrows - nn);
        if (r.pos != blk_end) {
            err = (r.pos < blk_end) ? ERR_TRAILING_BYTES : ERR_TRUNCATED;
            break;
        }
    }

    if (err == ERR_OK && r.pos != payload_end)
        err = (r.pos < payload_end) ? ERR_TRAILING_BYTES : ERR_TRUNCATED;

    if (err == ERR_OK && dump_mode) {
        FILE *fp = fopen(dump_path, "wb");
        if (!fp) {
            err = ERR_BAD_ARGS;
        } else {
            for (uint16_t c = 0; c < ncols; ++c) {
                const char *tag = cols[c].ctype == TYPE_STR_DICT ? "str:dict" :
                    (cols[c].codec == CODEC_RLE_BP ? "int:rle" :
                     (cols[c].codec == CODEC_DELTA_ZZ ? "int:delta" : "int:plain"));
                fprintf(fp, "%s%s", c ? "\t" : "", tag);
            }
            fputc('\n', fp);
            uint32_t cur[MAX_COLS];
            memset(cur, 0, sizeof(cur));
            for (uint32_t row = 0; row < nrows; ++row) {
                for (uint16_t c = 0; c < ncols; ++c) {
                    if (c) fputc('\t', fp);
                    if (cols[c].has_nulls && !bm_get(cols[c].bm, row)) {
                        fputs("\\N", fp);
                    } else if (cols[c].ctype == TYPE_INT64) {
                        fprintf(fp, "%" PRId64, cols[c].ivals[cur[c]++]);
                    } else {
                        const DictEntry *e = &cols[c].dict[cols[c].sidx[cur[c]++]];
                        fwrite(e->ptr, 1, e->len, fp);
                    }
                }
                fputc('\n', fp);
            }
            if (fclose(fp) != 0) err = ERR_BAD_ARGS;
        }
    }

    if (dump_mode && cols) {
        for (uint16_t c = 0; c < ncols; ++c) {
            free(cols[c].ivals);
            free(cols[c].sidx);
            free(cols[c].dict);
        }
        free(cols);
    }

    if (err != ERR_OK) { if (!quiet) emit_error(err); return 1; }
    if (out_ck) *out_ck = h;
    if (out_nulls) *out_nulls = nulls;
    if (!quiet)
        printf("{\"rows\":%" PRIu32 ",\"cols\":%" PRIu16 ",\"nulls\":%" PRIu64
               ",\"checksum\":\"%016" PRIx64 "\"}\n", nrows, ncols, nulls, h);
    return 0;
}

/* ---------------- encoder ---------------- */

static int enc_rle_bp(ByteBuf *out, const uint64_t *vals, uint32_t nn, uint8_t bw) {
    uint32_t i = 0;
    uint8_t byte_w = (uint8_t)((bw + 7u) / 8u);
    while (i < nn) {
        uint32_t run = 1;
        while (i + run < nn && vals[i + run] == vals[i]) run++;
        if (run >= 2u) {
            /* Genuine run of equal values: emit RLE. */
            if (bb_uleb(out, (uint64_t)run << 1)) return -1;
            for (uint8_t b = 0; b < byte_w; ++b)
                if (bb_u8(out, (uint8_t)(vals[i] >> (b * 8)))) return -1;
            i += run;
        } else {
            /* Bit-packed chunk: whole groups of 8, capped at 64 items. */
            uint32_t remain = nn - i;
            uint32_t take = remain < 64u ? ((remain + 7u) & ~7u) : 64u;
            uint32_t groups = take / 8u;
            if (bb_uleb(out, (((uint64_t)groups) << 1) | 1ULL)) return -1;
            size_t nb = (size_t)groups * bw;
            size_t st = out->len;
            if (bb_reserve(out, nb ? nb : 1)) return -1;
            memset(out->data + st, 0, nb);
            out->len += nb;
            uint64_t bit = 0;
            for (uint32_t s = 0; s < groups * 8u; ++s) {
                uint64_t v = (i + s < nn) ? vals[i + s] : 0ULL;
                for (uint8_t b = 0; b < bw; ++b) {
                    if ((v >> b) & 1ULL)
                        out->data[st + ((bit + b) >> 3)] |=
                            (uint8_t)(1u << ((bit + b) & 7u));
                }
                bit += bw;
            }
            i += take;
        }
    }
    return 0;
}

static int encode_file(const char *in_path, const char *out_path) {
    size_t flen = 0;
    ErrCode err = ERR_OK;
    uint8_t *raw = read_all(in_path, &flen, &err);
    if (!raw) { emit_error(err); return 1; }
    char *text = (char *)raw;
    char *nl = strchr(text, '\n');
    size_t hl = nl ? (size_t)(nl - text) : flen;
    if (hl && text[hl - 1] == '\r') hl--;
    uint8_t ctypes[MAX_COLS], codecs[MAX_COLS];
    uint16_t ncols = 0;
    size_t p = 0;
    while (p <= hl) {
        size_t q = p; while (q < hl && text[q] != '\t') q++;
        size_t sl = q - p;
        if (ncols >= MAX_COLS) { emit_error(ERR_BAD_LIMIT); free(raw); return 1; }
        if (sl == 9 && memcmp(text + p, "int:plain", 9) == 0) { ctypes[ncols] = 0; codecs[ncols] = 0; }
        else if (sl == 7 && memcmp(text + p, "int:rle", 7) == 0) { ctypes[ncols] = 0; codecs[ncols] = 1; }
        else if (sl == 9 && memcmp(text + p, "int:delta", 9) == 0) { ctypes[ncols] = 0; codecs[ncols] = 2; }
        else { ctypes[ncols] = 1; codecs[ncols] = 3; }
        ncols++;
        if (q == hl) break;
        p = q + 1;
    }
    uint32_t nrows = 0;
    size_t cur = nl ? (size_t)(nl - text) + 1 : flen, sc = cur;
    while (sc < flen) {
        size_t e = sc; while (e < flen && text[e] != '\n') e++;
        if (e > sc) nrows++;
        sc = e < flen ? e + 1 : flen;
    }
    if (nrows > MAX_ROWS) { emit_error(ERR_BAD_LIMIT); free(raw); return 1; }
    size_t bmb = ((size_t)nrows + 7u) / 8u;
    uint8_t **bms = (uint8_t **)xmalloc((size_t)ncols * sizeof(uint8_t *), &err);
    bool *hasn = (bool *)xmalloc((size_t)ncols * sizeof(bool), &err);
    uint32_t *nns = (uint32_t *)xmalloc((size_t)ncols * sizeof(uint32_t), &err);
    int64_t **ints = (int64_t **)xmalloc((size_t)ncols * sizeof(int64_t *), &err);
    const char ***strs = (const char ***)xmalloc((size_t)ncols * sizeof(char **), &err);
    uint32_t **slens = (uint32_t **)xmalloc((size_t)ncols * sizeof(uint32_t *), &err);
    if (err) goto enc_fail;
    memset(bms, 0, (size_t)ncols * sizeof(*bms));
    memset(hasn, 0, (size_t)ncols * sizeof(bool));
    memset(nns, 0, (size_t)ncols * sizeof(uint32_t));
    memset(ints, 0, (size_t)ncols * sizeof(*ints));
    memset(strs, 0, (size_t)ncols * sizeof(*strs));
    memset(slens, 0, (size_t)ncols * sizeof(*slens));
    for (uint16_t c = 0; c < ncols; ++c) {
        bms[c] = (uint8_t *)xmalloc(bmb ? bmb : 1, &err);
        if (err) goto enc_fail;
        memset(bms[c], 0, bmb ? bmb : 1);
        if (ctypes[c] == 0) {
            ints[c] = (int64_t *)xmalloc((size_t)(nrows ? nrows : 1) * sizeof(int64_t), &err);
        } else {
            strs[c] = (const char **)xmalloc((size_t)(nrows ? nrows : 1) * sizeof(char *), &err);
            if (!err) slens[c] = (uint32_t *)xmalloc((size_t)(nrows ? nrows : 1) * sizeof(uint32_t), &err);
        }
        if (err) goto enc_fail;
    }
    {
        uint32_t rr = 0;
        while (cur < flen) {
            size_t e = cur; while (e < flen && text[e] != '\n') e++;
            size_t tr = (e > cur && text[e - 1] == '\r') ? e - 1 : e;
            if (tr > cur) {
                size_t fp = cur;
                for (uint16_t c = 0; c < ncols; ++c) {
                    size_t fq = fp; while (fq < tr && text[fq] != '\t') fq++;
                    size_t fl = fq - fp;
                    if (fl == 2 && text[fp] == '\\' && text[fp + 1] == 'N') {
                        hasn[c] = true;
                    } else {
                        bms[c][rr >> 3] |= (uint8_t)(1u << (rr & 7u));
                        if (ctypes[c] == 0) {
                            char tmp[64];
                            if (fl >= sizeof(tmp)) { err = ERR_BAD_ARGS; goto enc_fail; }
                            memcpy(tmp, text + fp, fl); tmp[fl] = 0;
                            ints[c][nns[c]++] = (int64_t)strtoll(tmp, NULL, 10);
                        } else {
                            strs[c][nns[c]] = text + fp;
                            slens[c][nns[c]] = (uint32_t)fl;
                            nns[c]++;
                        }
                    }
                    fp = fq < tr ? fq + 1 : tr;
                }
                rr++;
            }
            cur = e < flen ? e + 1 : flen;
        }
    }
    {
        ByteBuf payload = {0};
        uint64_t uncomp = 0;
        for (uint16_t c = 0; c < ncols; ++c) {
            ByteBuf body = {0};
            uint32_t nn = nns[c];
            if (hasn[c] && bmb) {
                if (bb_push(&body, bms[c], bmb)) { err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2; }
            }
            if (ctypes[c] == 0 && codecs[c] == 0) {
                uncomp += (uint64_t)nn * 8;
                for (uint32_t i = 0; i < nn; ++i) {
                    uint8_t b[8]; wr_u64(b, (uint64_t)ints[c][i]);
                    if (bb_push(&body, b, 8)) { err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2; }
                }
            } else if (ctypes[c] == 0 && codecs[c] == 1) {
                uncomp += (uint64_t)nn * 8;
                int64_t mn = nn ? ints[c][0] : 0;
                for (uint32_t i = 1; i < nn; ++i) if (ints[c][i] < mn) mn = ints[c][i];
                uint64_t md = 0;
                uint64_t *ds = (uint64_t *)xmalloc((size_t)(nn ? nn : 1) * sizeof(uint64_t), &err);
                if (!ds) { free(payload.data); free(body.data); goto enc_fail2; }
                for (uint32_t i = 0; i < nn; ++i) {
                    ds[i] = (uint64_t)ints[c][i] - (uint64_t)mn;
                    if (ds[i] > md) md = ds[i];
                }
                uint8_t bw = bits_need(md);
                if (bb_u8(&body, bw)) { err = ERR_BAD_LIMIT; free(ds); free(payload.data); free(body.data); goto enc_fail2; }
                uint8_t b8[8]; wr_u64(b8, (uint64_t)mn);
                if (bb_push(&body, b8, 8) || enc_rle_bp(&body, ds, nn, bw)) {
                    err = ERR_BAD_LIMIT; free(ds); free(payload.data); free(body.data); goto enc_fail2;
                }
                free(ds);
            } else if (ctypes[c] == 0 && codecs[c] == 2) {
                uncomp += (uint64_t)nn * 8;
                uint64_t prev = 0;
                for (uint32_t i = 0; i < nn; ++i) {
                    uint64_t v = (uint64_t)ints[c][i];
                    if (bb_uleb(&body, zz_enc(i ? (int64_t)(v - prev) : (int64_t)v))) {
                        err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2;
                    }
                    prev = v;
                }
            } else {
                const char **ds = (const char **)xmalloc((size_t)(nn ? nn : 1) * sizeof(char *), &err);
                uint32_t *dl = (uint32_t *)xmalloc((size_t)(nn ? nn : 1) * sizeof(uint32_t), &err);
                uint64_t *ix = (uint64_t *)xmalloc((size_t)(nn ? nn : 1) * sizeof(uint64_t), &err);
                if (err) { free(ds); free(dl); free(ix); free(payload.data); free(body.data); goto enc_fail2; }
                uint32_t dsz = 0;
                for (uint32_t i = 0; i < nn; ++i) {
                    uncomp += slens[c][i];
                    uint32_t f = dsz;
                    for (uint32_t d = 0; d < dsz; ++d)
                        if (dl[d] == slens[c][i] && memcmp(ds[d], strs[c][i], dl[d]) == 0) { f = d; break; }
                    if (f == dsz) { ds[dsz] = strs[c][i]; dl[dsz] = slens[c][i]; dsz++; }
                    ix[i] = f;
                }
                bool dfb = bb_uleb(&body, dsz);
                for (uint32_t d = 0; d < dsz && !dfb; ++d)
                    dfb = bb_uleb(&body, dl[d]) || bb_push(&body, ds[d], dl[d]);
                uint8_t bw = dsz > 1 ? bits_need(dsz - 1) : 0;
                if (!dfb) dfb = bb_u8(&body, bw) || enc_rle_bp(&body, ix, nn, bw);
                free(ds); free(dl); free(ix);
                if (dfb) { err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2; }
            }
            if (uncomp > MAX_HINT) { err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2; }
            uint8_t ch[COLHDR_LEN] = { ctypes[c], codecs[c], hasn[c] ? 1u : 0u, 0, 0, 0, 0 };
            wr_u32(ch + 3, (uint32_t)body.len);
            if (bb_push(&payload, ch, COLHDR_LEN) || bb_push(&payload, body.data, body.len)) {
                err = ERR_BAD_LIMIT; free(payload.data); free(body.data); goto enc_fail2;
            }
            free(body.data);
        }
        if (payload.len > UINT32_MAX - HDR_LEN - 4u) { err = ERR_BAD_LIMIT; free(payload.data); goto enc_fail2; }
        ByteBuf fr = {0};
        uint8_t fh[HDR_LEN];
        memcpy(fh, "CFR1", 4); fh[4] = 1; fh[5] = 1;
        wr_u16(fh + 6, ncols); wr_u32(fh + 8, nrows);
        wr_u32(fh + 12, (uint32_t)uncomp); wr_u32(fh + 16, (uint32_t)payload.len);
        if (bb_push(&fr, fh, HDR_LEN) || bb_push(&fr, payload.data, payload.len)) {
            err = ERR_BAD_LIMIT; free(fr.data); free(payload.data); goto enc_fail2;
        }
        uint32_t crc = calc_crc32(fr.data, fr.len);
        uint8_t cb[4]; wr_u32(cb, crc);
        if (bb_push(&fr, cb, 4)) { err = ERR_BAD_LIMIT; free(fr.data); free(payload.data); goto enc_fail2; }
        FILE *out = fopen(out_path, "wb");
        if (!out) { err = ERR_BAD_ARGS; free(fr.data); free(payload.data); goto enc_fail2; }
        if (fwrite(fr.data, 1, fr.len, out) != fr.len || fclose(out) != 0) {
            err = ERR_BAD_ARGS; free(fr.data); free(payload.data); goto enc_fail2;
        }
        free(fr.data);
        free(payload.data);
    }
    for (uint16_t c = 0; c < ncols; ++c) { free(bms[c]); free(ints[c]); free(strs[c]); free(slens[c]); }
    free(bms); free(hasn); free(nns); free(ints); free(strs); free(slens); free(raw);
    printf("{\"ok\":true}\n");
    return 0;

enc_fail2:
    for (uint16_t c = 0; c < ncols; ++c) { free(bms[c]); free(ints[c]); free(strs[c]); free(slens[c]); }
enc_fail:
    free(bms); free(hasn); free(nns); free(ints); free(strs); free(slens); free(raw);
    if (err == ERR_OK) err = ERR_BAD_LIMIT;
    emit_error(err);
    return 1;
}

/* ---------------- benchmark ---------------- */

static int run_bench(int size_mb) {
    if (size_mb <= 0) { emit_error(ERR_BAD_ARGS); return 1; }
    uint32_t nrows = 400000u;
    size_t bmb = ((size_t)nrows + 7u) / 8u;
    ErrCode berr = ERR_OK;
    uint8_t *bm = (uint8_t *)xmalloc(bmb, &berr);
    if (!bm) { emit_error(berr); return 1; }
    memset(bm, 0, bmb);
    uint32_t nn = 0;
    for (uint32_t i = 0; i < nrows; ++i)
        if (i % 13u) { bm[i >> 3] |= (uint8_t)(1u << (i & 7u)); nn++; }
    ByteBuf payload = {0};
    uint64_t uncomp = 0;

    {
        ByteBuf b = {0};
        if (bb_push(&b, bm, bmb)) berr = ERR_BAD_LIMIT;
        for (uint32_t i = 0; i < nn && !berr; ++i) {
            uint8_t x[8]; wr_u64(x, 1000000ULL + (uint64_t)i * 7ULL);
            if (bb_push(&b, x, 8)) berr = ERR_BAD_LIMIT;
        }
        uncomp += (uint64_t)nn * 8;
        uint8_t ch[COLHDR_LEN] = {0, 0, 1, 0, 0, 0, 0};
        wr_u32(ch + 3, (uint32_t)b.len);
        if (!berr && (bb_push(&payload, ch, COLHDR_LEN) || bb_push(&payload, b.data, b.len))) berr = ERR_BAD_LIMIT;
        free(b.data);
    }
    {
        ByteBuf b = {0};
        uint64_t *v = (uint64_t *)xmalloc((size_t)nrows * sizeof(uint64_t), &berr);
        if (berr) { free(bm); free(payload.data); emit_error(berr); return 1; }
        for (uint32_t i = 0; i < nrows; ++i) v[i] = (i * 17u) % 4096u;
        if (bb_u8(&b, 12)) berr = ERR_BAD_LIMIT;
        uint8_t x[8]; wr_u64(x, 500);
        if (!berr && bb_push(&b, x, 8)) berr = ERR_BAD_LIMIT;
        if (!berr && enc_rle_bp(&b, v, nrows, 12)) berr = ERR_BAD_LIMIT;
        free(v);
        uncomp += (uint64_t)nrows * 8;
        uint8_t ch[COLHDR_LEN] = {0, 1, 0, 0, 0, 0, 0};
        wr_u32(ch + 3, (uint32_t)b.len);
        if (!berr && (bb_push(&payload, ch, COLHDR_LEN) || bb_push(&payload, b.data, b.len))) berr = ERR_BAD_LIMIT;
        free(b.data);
    }
    {
        ByteBuf b = {0};
        for (uint32_t i = 0; i < nrows && !berr; ++i)
            if (bb_uleb(&b, zz_enc(i ? ((i & 1u) ? 3 : -1) : 1000))) berr = ERR_BAD_LIMIT;
        uncomp += (uint64_t)nrows * 8;
        uint8_t ch[COLHDR_LEN] = {0, 2, 0, 0, 0, 0, 0};
        wr_u32(ch + 3, (uint32_t)b.len);
        if (!berr && (bb_push(&payload, ch, COLHDR_LEN) || bb_push(&payload, b.data, b.len))) berr = ERR_BAD_LIMIT;
        free(b.data);
    }
    static const char *d[8] = {
        "svc_alpha_us_east_01_primary_worker",
        "svc_beta_eu_west_02_standby_worker",
        "svc_gamma_ap_south_03_edge_cache_n",
        "svc_delta_us_west_04_ingest_shard_",
        "svc_epsilon_eu_cent_05_index_compa",
        "svc_zeta_ap_east_06_query_router_n",
        "svc_eta_sa_east_07_storage_replica",
        "svc_theta_me_cent_08_telemetry_snk"
    };
    for (int sc = 0; sc < 3; ++sc) {
        ByteBuf b = {0};
        if (bb_uleb(&b, 8)) berr = ERR_BAD_LIMIT;
        for (int i = 0; i < 8 && !berr; ++i)
            if (bb_uleb(&b, strlen(d[i])) || bb_push(&b, d[i], strlen(d[i]))) berr = ERR_BAD_LIMIT;
        if (!berr && bb_u8(&b, 3)) berr = ERR_BAD_LIMIT;
        uint64_t *ix = (uint64_t *)xmalloc((size_t)nrows * sizeof(uint64_t), &berr);
        if (berr) { free(b.data); free(bm); free(payload.data); emit_error(berr); return 1; }
        for (uint32_t i = 0; i < nrows; ++i) {
            ix[i] = (i * (5u + (uint32_t)sc) + (i >> 3)) & 7u;
            uncomp += strlen(d[ix[i]]);
        }
        if (enc_rle_bp(&b, ix, nrows, 3)) berr = ERR_BAD_LIMIT;
        free(ix);
        uint8_t ch[COLHDR_LEN] = {1, 3, 0, 0, 0, 0, 0};
        wr_u32(ch + 3, (uint32_t)b.len);
        if (!berr && (bb_push(&payload, ch, COLHDR_LEN) || bb_push(&payload, b.data, b.len))) berr = ERR_BAD_LIMIT;
        free(b.data);
    }
    free(bm);
    if (berr) { free(payload.data); emit_error(berr); return 1; }

    ByteBuf fr = {0};
    uint8_t fh[HDR_LEN];
    memcpy(fh, "CFR1", 4); fh[4] = 1; fh[5] = 1;
    wr_u16(fh + 6, 6); wr_u32(fh + 8, nrows);
    wr_u32(fh + 12, (uint32_t)uncomp); wr_u32(fh + 16, (uint32_t)payload.len);
    if (bb_push(&fr, fh, HDR_LEN) || bb_push(&fr, payload.data, payload.len)) berr = ERR_BAD_LIMIT;
    uint32_t crc = calc_crc32(fr.data, fr.len);
    uint8_t cb[4]; wr_u32(cb, crc);
    if (!berr && bb_push(&fr, cb, 4)) berr = ERR_BAD_LIMIT;
    free(payload.data);
    if (berr) { free(fr.data); emit_error(berr); return 1; }

    size_t target = (size_t)size_mb * 1024u * 1024u;
    int reps = (int)((target + fr.len - 1u) / fr.len);
    if (reps < 1) reps = 1;
    /* warm up caches so the timed window reflects steady-state throughput */
    uint64_t warm_ck = 0;
    for (int w = 0; w < 2; ++w) {
        if (decode_frame(fr.data, fr.len, NULL, &warm_ck, NULL, true) != 0) {
            free(fr.data); emit_error(ERR_BAD_STREAM); return 1;
        }
    }
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t ck = 0;
    for (int i = 0; i < reps; ++i) {
        if (decode_frame(fr.data, fr.len, NULL, &ck, NULL, true) != 0) {
            free(fr.data); emit_error(ERR_BAD_STREAM); return 1;
        }
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mb = ((double)fr.len * (double)reps) / (1024.0 * 1024.0);
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    printf("{\"bytes\":%zu,\"reps\":%d,\"seconds\":%.6f,\"mb_per_sec\":%.2f,\"max_rss\":%ld,\"checksum\":\"%016" PRIx64 "\"}\n",
           fr.len * (size_t)reps, reps, sec, sec > 0 ? mb / sec : 0.0, ru.ru_maxrss, ck);
    free(fr.data);
    return 0;
}

/* ---------------- CLI ---------------- */

int main(int argc, char **argv) {
    if (argc < 2) { emit_error(ERR_BAD_ARGS); return 1; }
    if (strcmp(argv[1], "encode") == 0 && argc == 4)
        return encode_file(argv[2], argv[3]);
    if (strcmp(argv[1], "decode") == 0 && (argc == 3 || argc == 5)) {
        const char *path = argv[2];
        const char *dump_path = NULL;
        if (argc == 5) {
            if (strcmp(argv[3], "--dump") != 0) { emit_error(ERR_BAD_ARGS); return 1; }
            dump_path = argv[4];
        }
        size_t len = 0;
        ErrCode err = ERR_OK;
        uint8_t *buf = read_all(path, &len, &err);
        if (!buf) { emit_error(err); return 1; }
        int rc = decode_frame(buf, len, dump_path, NULL, NULL, false);
        free(buf);
        return rc;
    }
    if (strcmp(argv[1], "bench") == 0 && argc == 3)
        return run_bench(atoi(argv[2]));
    emit_error(ERR_BAD_ARGS);
    return 1;
}
