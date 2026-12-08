/*
 * bencodez (BCZ2) -- strict canonical multi-frame nested container decoder.
 *
 * Design goals (see README.md for the wire specification):
 *   - Sequential streaming: the 24-byte file header and each 20-byte frame
 *     header are validated as they are read; only one frame payload is ever
 *     resident at a time in reusable, bounded ( <= 1 MiB ) buffers.
 *   - Full boundary checks on the LZ77 control/literal/token bitstream and
 *     on every nested value; no out-of-bounds read/write is reachable.
 *   - Canonical parser: strict signed-64 integers (no empty / -0 / leading
 *     zero / sign junk / overflow), strict unsigned decimal byte-string
 *     lengths, strict UTF-8 (no NUL) dictionary keys checked for adjacent
 *     strictly-ascending unsigned-byte order, 64-container depth cap and
 *     per-frame node cap.
 *   - Every rejection carries the specification error code on stdout and
 *     exits with status 1; the process is safe under ASan+UBSan.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define BCZ_MAGIC        "BCZ2"
#define BCZ_FRAM_MAGIC   "BFRM"
#define BCZ_VERSION      2u
#define BCZ_FLAG_COMP    0x0001u
#define BCZ_MAX_FRAMES   4096u
#define BCZ_MAX_NODES    65536u
#define BCZ_MIN_LEN      1u
#define BCZ_MAX_LEN      1048576u   /* 1 MiB cap for comp_len / uncomp_len */
#define BCZ_MAX_DEPTH    64
#define BCZ_BOMB_RATIO   32u

#define FNV_OFFSET_BASIS 14695981039346656037ULL
#define FNV_PRIME        1099511628211ULL

/* ---------------- little-endian helpers (bounds-safe by callers) -------- */

static uint16_t rd16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void wr16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

/* ---------------- IEEE CRC32 (same polynomial as zlib) ------------------- */

static uint32_t crc_table[256];
static int crc_table_ready = 0;

static void crc_init(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
        crc_table[i] = c;
    }
    crc_table_ready = 1;
}

static uint32_t crc32_ieee(const uint8_t *d, size_t n) {
    if (!crc_table_ready) crc_init();
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++)
        crc = crc_table[(crc ^ (uint32_t)d[i]) & 0xFFu] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}

/* ---------------- FNV-1a 64-bit digest over uncompressed payloads -------- */

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)d[i];
        h *= FNV_PRIME; /* unsigned wrap is well-defined */
    }
    return h;
}

/* ---------------- error codes ------------------------------------------- */

enum err {
    E_OK = 0,
    E_BAD_MAGIC,
    E_BAD_VERSION,
    E_BAD_FLAGS,
    E_BAD_HEADER,
    E_BAD_CRC,
    E_TRUNCATED,
    E_TRAILING_DATA,
    E_BAD_FRAME_MAGIC,
    E_BAD_CODEC,
    E_BAD_FRAME_HEADER,
    E_BAD_LENGTH,
    E_BOMB_LIMIT,
    E_BAD_LZ,
    E_BAD_INT,
    E_BAD_STR,
    E_BAD_DICT_KEY,
    E_BAD_UTF8,
    E_BAD_DICT_ORDER,
    E_DEPTH_LIMIT,
    E_NODE_LIMIT,
    E_TRAILING_VALUE,
    E_BAD_SYNTAX,
    E_IO
};

static const char *err_name(int e) {
    switch (e) {
        case E_BAD_MAGIC:        return "BAD_MAGIC";
        case E_BAD_VERSION:      return "BAD_VERSION";
        case E_BAD_FLAGS:        return "BAD_FLAGS";
        case E_BAD_HEADER:       return "BAD_HEADER";
        case E_BAD_CRC:          return "BAD_CRC";
        case E_TRUNCATED:        return "TRUNCATED";
        case E_TRAILING_DATA:    return "TRAILING_DATA";
        case E_BAD_FRAME_MAGIC:  return "BAD_FRAME_MAGIC";
        case E_BAD_CODEC:        return "BAD_CODEC";
        case E_BAD_FRAME_HEADER: return "BAD_FRAME_HEADER";
        case E_BAD_LENGTH:       return "BAD_LENGTH";
        case E_BOMB_LIMIT:       return "BOMB_LIMIT";
        case E_BAD_LZ:           return "BAD_LZ";
        case E_BAD_INT:          return "BAD_INT";
        case E_BAD_STR:          return "BAD_STR";
        case E_BAD_DICT_KEY:     return "BAD_DICT_KEY";
        case E_BAD_UTF8:         return "BAD_UTF8";
        case E_BAD_DICT_ORDER:   return "BAD_DICT_ORDER";
        case E_DEPTH_LIMIT:      return "DEPTH_LIMIT";
        case E_NODE_LIMIT:       return "NODE_LIMIT";
        case E_TRAILING_VALUE:   return "TRAILING_VALUE";
        case E_BAD_SYNTAX:       return "BAD_SYNTAX";
        default:                 return "IO_ERROR";
    }
}

/* ---------------- strict UTF-8 validation for dictionary keys ----------- */
/* Returns 1 iff s[0..n) is well-formed UTF-8 and contains no NUL byte. */
static int utf8_key_ok(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c == 0x00u) return 0;
        if (c < 0x80u) { i++; continue; }
        size_t need;
        uint32_t cp;
        if ((c & 0xE0u) == 0xC0u) {          /* 2-byte lead 110xxxxx */
            need = 2; cp = (uint32_t)(c & 0x1Fu);
        } else if ((c & 0xF0u) == 0xE0u) {   /* 3-byte lead 1110xxxx */
            need = 3; cp = (uint32_t)(c & 0x0Fu);
        } else if ((c & 0xF8u) == 0xF0u) {   /* 4-byte lead 11110xxx */
            need = 4; cp = (uint32_t)(c & 0x07u);
        } else {
            return 0;                        /* stray continuation / bad lead */
        }
        if (i + need > n) return 0;          /* truncated multibyte sequence */
        for (size_t j = 1; j < need; j++) {
            uint8_t cc = s[i + j];
            if ((cc & 0xC0u) != 0x80u) return 0;
            cp = (cp << 6) | (uint32_t)(cc & 0x3Fu);
        }
        /* reject overlong encodings, UTF-16 surrogates and > U+10FFFF */
        if ((need == 2 && cp < 0x80u) ||
            (need == 3 && cp < 0x800u) ||
            (need == 4 && cp < 0x10000u))
            return 0;
        if (cp >= 0xD800u && cp <= 0xDFFFu) return 0;
        if (cp > 0x10FFFFu) return 0;
        i += need;
    }
    return 1;
}

/* Strict unsigned-byte lexicographic ordering: a < b. */
static int key_strict_less(const uint8_t *a, size_t na,
                          const uint8_t *b, size_t nb) {
    size_t m = na < nb ? na : nb;
    int c = (m != 0) ? memcmp(a, b, m) : 0;
    if (c != 0) return c < 0;
    return na < nb;
}

/* ---------------- LZ77 bitstream decompressor --------------------------- */
/*
 * Control bytes are consumed whole, flags LSB-first.  A 0 flag emits one
 * literal byte; a 1 flag emits a little-endian uint16 token with
 * dist = (token >> 4) + 1 and len = (token & 0xF) + 3.  Decoding stops as
 * soon as out reaches ulen; every input access and every output write is
 * bounds-checked.  Any truncation, backward-reference out of range, output
 * overrun or unconsumed input byte is E_BAD_LZ.
 */
static int lz_decompress(const uint8_t *in, size_t in_len,
                        uint8_t *out, size_t ulen) {
    size_t ip = 0;
    size_t op = 0;

    while (op < ulen) {
        if (ip >= in_len) return E_BAD_LZ;              /* missing ctrl */
        uint8_t ctrl = in[ip++];

        for (int bit = 0; bit < 8; bit++) {
            if (op >= ulen) break;                     /* full: stop reading */

            if ((ctrl & (uint8_t)(1u << bit)) == 0) {
                if (ip >= in_len) return E_BAD_LZ;     /* truncated literal */
                out[op++] = in[ip++];
            } else {
                if (in_len - ip < 2) return E_BAD_LZ;  /* truncated token */
                uint16_t token = (uint16_t)(in[ip] | ((uint16_t)in[ip + 1] << 8));
                ip += 2;

                size_t dist = (size_t)(token >> 4) + 1u;
                size_t mlen = (size_t)(token & 0x0Fu) + 3u;

                if (dist > op) return E_BAD_LZ;        /* back-ref before start */
                if (mlen > ulen - op) return E_BAD_LZ; /* would pass declared end */

                /* Byte-at-a-time copy also implements overlapping (RLE) runs. */
                for (size_t k = 0; k < mlen; k++)
                    out[op + k] = out[op - dist + k];
                op += mlen;
            }
        }
    }

    if (op != ulen) return E_BAD_LZ;
    if (ip != in_len) return E_BAD_LZ;                 /* leftover input bytes */
    return E_OK;
}

/* ---------------- canonical nested value parser ------------------------ */

typedef struct {
    const uint8_t *s;
    size_t n;
    size_t pos;
    uint64_t nodes;       /* nodes counted in the current frame */
    uint32_t max_nodes;   /* per-frame cap from the file header */
    int depth;            /* currently open containers */
} Parser;

static int parse_value(Parser *p);

static int bump_node(Parser *p) {
    p->nodes++;
    if (p->nodes > (uint64_t)p->max_nodes) return E_NODE_LIMIT;
    return E_OK;
}

/* i<decimal>e -- strict canonical signed 64-bit integer. Current char 'i'. */
static int parse_int(Parser *p) {
    size_t q = p->pos + 1;
    int neg = 0;

    if (q < p->n && p->s[q] == '-') { neg = 1; q++; }
    if (q >= p->n) return E_BAD_INT;                   /* bare "i" / "i-" */

    uint8_t d0 = p->s[q];
    if (d0 < '0' || d0 > '9') return E_BAD_INT;       /* "ie", "i+1e", ... */

    /* Leading zero: "i01e" / "i-01e" (a second digit follows the 0). */
    if (d0 == '0' && q + 1 < p->n &&
        p->s[q + 1] >= '0' && p->s[q + 1] <= '9')
        return E_BAD_INT;
    /* Negative zero is never canonical ("i-0e"). */
    if (d0 == '0' && neg) return E_BAD_INT;

    uint64_t mag = 0;
    /* Negative magnitude may reach 2^63; positive only INT64_MAX. */
    uint64_t lim = neg ? 0x8000000000000000ULL : 0x7FFFFFFFFFFFFFFFULL;

    while (q < p->n && p->s[q] >= '0' && p->s[q] <= '9') {
        unsigned d = (unsigned)(p->s[q] - '0');
        if (mag > lim / 10u ||
            (mag == lim / 10u && (uint64_t)d > lim % 10u))
            return E_BAD_INT;                          /* i64 overflow */
        mag = mag * 10u + (uint64_t)d;
        q++;
    }

    if (q >= p->n) return E_TRUNCATED;                  /* missing 'e' */
    if (p->s[q] != 'e') return E_BAD_INT;             /* non-decimal char */
    q++;
    p->pos = q;
    return E_OK;
}

/*
 * <unsigned-decimal-length>:<bytes>. Current char is a digit.
 * On success the out_data and out_len parameters describe the payload
 * inside p->s (no copy is made).
 */
static int parse_bytestring(Parser *p, const uint8_t **out_data, size_t *out_len) {
    size_t q = p->pos;
    uint64_t len = 0;

    while (q < p->n && p->s[q] >= '0' && p->s[q] <= '9') {
        unsigned d = (unsigned)(p->s[q] - '0');
        if (len <= UINT64_MAX / 10u) len = len * 10u + (uint64_t)d;
        else len = UINT64_MAX;                          /* saturate; fails bounds */
        q++;
    }

    if (q == p->pos) return E_BAD_STR;                 /* no digits */
    if (p->s[p->pos] == '0' && q > p->pos + 1)
        return E_BAD_STR;                              /* leading-zero length */
    if (q >= p->n || p->s[q] != ':')
        return E_BAD_STR;                              /* missing ':' */
    q++;                                               /* consume ':' */

    size_t avail = p->n - q;
    if (len > (uint64_t)avail) return E_TRUNCATED;     /* declared len OOB */

    if (out_data) *out_data = p->s + q;
    if (out_len) *out_len = (size_t)len;
    p->pos = q + (size_t)len;
    return E_OK;
}

static int parse_list_body(Parser *p) {
    p->pos++;                                          /* consume 'l' */
    for (;;) {
        if (p->pos >= p->n) return E_TRUNCATED;        /* unclosed list */
        if (p->s[p->pos] == 'e') { p->pos++; p->depth--; return E_OK; }
        int rc = parse_value(p);
        if (rc != E_OK) return rc;
    }
}

static int parse_dict_body(Parser *p) {
    p->pos++;                                          /* consume 'd' */
    const uint8_t *prev_key = NULL;
    size_t prev_len = 0;

    for (;;) {
        if (p->pos >= p->n) return E_TRUNCATED;        /* unclosed dict */
        if (p->s[p->pos] == 'e') { p->pos++; p->depth--; return E_OK; }

        /* A dictionary key must itself be a byte string (starts with digit). */
        uint8_t kc = p->s[p->pos];
        if (kc < '0' || kc > '9') return E_BAD_DICT_KEY;

        int rc = bump_node(p);                         /* the key is a node */
        if (rc != E_OK) return rc;

        const uint8_t *kptr;
        size_t klen;
        rc = parse_bytestring(p, &kptr, &klen);
        if (rc != E_OK) return rc;

        if (!utf8_key_ok(kptr, klen)) return E_BAD_UTF8;

        if (prev_key != NULL &&
            !key_strict_less(prev_key, prev_len, kptr, klen))
            return E_BAD_DICT_ORDER;                   /* duplicate / reverse */
        prev_key = kptr;
        prev_len = klen;

        rc = parse_value(p);                           /* paired value */
        if (rc != E_OK) return rc;
    }
}

static int parse_value(Parser *p) {
    if (p->pos >= p->n) return E_TRUNCATED;
    uint8_t c = p->s[p->pos];

    if (c == 'l' || c == 'd') {
        if (p->depth >= BCZ_MAX_DEPTH) return E_DEPTH_LIMIT;
        int rc = bump_node(p);
        if (rc != E_OK) return rc;
        p->depth++;
        return c == 'l' ? parse_list_body(p) : parse_dict_body(p);
    }

    int rc = bump_node(p);
    if (rc != E_OK) return rc;

    if (c == 'i') return parse_int(p);
    if (c >= '0' && c <= '9') return parse_bytestring(p, NULL, NULL);
    return E_BAD_SYNTAX;                               /* illegal type prefix */
}

/* ---------------- bounded reusable buffer pool -------------------------- */

typedef struct {
    FILE *fp;
    uint8_t *cbuf;    /* current frame compressed/raw bytes */
    size_t ccap;
    uint8_t *dbuf;    /* LZ decompression target */
    size_t dcap;
} Reader;

static int ensure_cap(uint8_t **buf, size_t *cap, size_t need) {
    if (*cap >= need) return E_OK;
    size_t nc = *cap ? *cap : 4096;
    while (nc < need) {
        if (nc > SIZE_MAX / 2u) return E_IO;
        nc *= 2u;
    }
    uint8_t *nb = (uint8_t *)realloc(*buf, nc);
    if (!nb) return E_IO;
    *buf = nb;
    *cap = nc;
    return E_OK;
}

/* Read exactly n bytes. E_OK full, E_TRUNCATED on EOF, E_IO on error. */
static int read_full(FILE *fp, uint8_t *buf, size_t n) {
    size_t got = 0;
    while (got < n) {
        size_t r = fread(buf + got, 1, n - got, fp);
        if (r == 0) return ferror(fp) ? E_IO : E_TRUNCATED;
        got += r;
    }
    return E_OK;
}

/* ---------------- container decode (streaming) -------------------------- */

static int decode_file(const char *path, int silent,
                       uint64_t *out_bytes, uint64_t *out_nodes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    (void)setvbuf(fp, NULL, _IOFBF, 1 << 16);

    Reader rd;
    memset(&rd, 0, sizeof(rd));
    rd.fp = fp;

    uint64_t total_nodes = 0;
    uint64_t total_bytes = 0;
    uint64_t digest = FNV_OFFSET_BASIS;
    int err = E_OK;

    uint8_t hdr[24];
    err = read_full(fp, hdr, sizeof(hdr));
    if (err != E_OK) { if (err == E_IO) err = E_TRUNCATED; goto done; }

    if (memcmp(hdr, BCZ_MAGIC, 4) != 0) { err = E_BAD_MAGIC; goto done; }

    uint16_t version = rd16(hdr + 4);
    if (version != BCZ_VERSION) { err = E_BAD_VERSION; goto done; }

    uint16_t flags = rd16(hdr + 6);
    if ((flags & 0xFFFEu) != 0) { err = E_BAD_FLAGS; goto done; }

    uint32_t frame_count = rd32(hdr + 8);
    uint32_t max_nodes   = rd32(hdr + 12);
    uint32_t reserved    = rd32(hdr + 16);

    if (frame_count < 1u || frame_count > BCZ_MAX_FRAMES) { err = E_BAD_HEADER; goto done; }
    if (max_nodes < 1u || max_nodes > BCZ_MAX_NODES)       { err = E_BAD_HEADER; goto done; }
    if (reserved != 0u)                                   { err = E_BAD_HEADER; goto done; }

    if (crc32_ieee(hdr, 20) != rd32(hdr + 20)) { err = E_BAD_CRC; goto done; }

    for (uint32_t f = 0; f < frame_count; f++) {
        uint8_t fh[20];
        err = read_full(fp, fh, sizeof(fh));
        if (err != E_OK) { if (err == E_IO) err = E_TRUNCATED; goto done; }

        if (memcmp(fh, BCZ_FRAM_MAGIC, 4) != 0) { err = E_BAD_FRAME_MAGIC; goto done; }

        uint16_t codec = rd16(fh + 4);
        if (codec != 0u && codec != 1u) { err = E_BAD_CODEC; goto done; }
        if (codec == 1u && (flags & BCZ_FLAG_COMP) == 0u) { err = E_BAD_CODEC; goto done; }

        if (rd16(fh + 6) != 0u) { err = E_BAD_FRAME_HEADER; goto done; }

        uint32_t clen = rd32(fh + 8);
        uint32_t ulen = rd32(fh + 12);
        uint32_t fcrc = rd32(fh + 16);

        if (clen < BCZ_MIN_LEN || clen > BCZ_MAX_LEN ||
            ulen < BCZ_MIN_LEN || ulen > BCZ_MAX_LEN) {
            err = E_BAD_LENGTH; goto done;
        }
        if (codec == 0u && clen != ulen) { err = E_BAD_LENGTH; goto done; }
        if ((uint64_t)ulen > (uint64_t)clen * BCZ_BOMB_RATIO) {
            err = E_BOMB_LIMIT; goto done;
        }

        err = ensure_cap(&rd.cbuf, &rd.ccap, (size_t)clen);
        if (err != E_OK) goto done;
        err = read_full(fp, rd.cbuf, (size_t)clen);
        if (err != E_OK) { if (err == E_IO) err = E_TRUNCATED; goto done; }

        const uint8_t *payload;
        size_t plen = (size_t)ulen;

        if (codec == 0u) {
            payload = rd.cbuf;
        } else {
            err = ensure_cap(&rd.dbuf, &rd.dcap, (size_t)ulen);
            if (err != E_OK) goto done;
            err = lz_decompress(rd.cbuf, (size_t)clen, rd.dbuf, (size_t)ulen);
            if (err != E_OK) goto done;
            payload = rd.dbuf;
        }

        if (crc32_ieee(payload, plen) != fcrc) { err = E_BAD_CRC; goto done; }

        Parser ps;
        ps.s = payload;
        ps.n = plen;
        ps.pos = 0;
        ps.nodes = 0;
        ps.max_nodes = max_nodes;
        ps.depth = 0;

        err = parse_value(&ps);
        if (err != E_OK) goto done;
        if (ps.pos != plen) { err = E_TRAILING_VALUE; goto done; }

        total_nodes += ps.nodes;
        total_bytes += plen;
        digest = fnv_upd(digest, payload, plen);
    }

    /* Any byte left after the declared frames is trailing container data. */
    int extra = fgetc(fp);
    if (extra != EOF) { err = E_TRAILING_DATA; goto done; }
    if (ferror(fp)) { err = E_TRUNCATED; goto done; }

    if (out_bytes) *out_bytes = total_bytes;
    if (out_nodes) *out_nodes = total_nodes;
    if (!silent) {
        printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"total_bytes\":%llu,"
               "\"digest\":\"%016llx\"}\n",
               (unsigned)frame_count,
               (unsigned long long)total_nodes,
               (unsigned long long)total_bytes,
               (unsigned long long)digest);
    }
    err = E_OK;

done:
    free(rd.cbuf);
    free(rd.dbuf);
    fclose(fp);

    if (err != E_OK) {
        if (!silent) printf("{\"ok\":false,\"error\":\"%s\"}\n", err_name(err));
        return 1;
    }
    return 0;
}

/* ---------------- 32 MiB standard benchmark ----------------------------- */

static int run_bench(void) {
    const char *path = "bench_tmp.bcz";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;

    uint32_t frames = 66;
    /* Build a ~512 KiB canonical bencode frame: one list of 256 dicts. */
    size_t cap = 600000;
    uint8_t *frm = (uint8_t *)malloc(cap);
    if (!frm) { fclose(fp); return 1; }
    size_t len = 0;
    frm[len++] = 'l';
    char chunk[2100];
    int cl = snprintf(chunk, sizeof(chunk),
                      "d3:key4:item3:numi123456e3:val2000:");
    memset(chunk + cl, 'A', 2000);
    chunk[cl + 2000] = 'e';
    size_t item_len = (size_t)cl + 2001u;
    for (int i = 0; i < 256; i++) {
        memcpy(frm + len, chunk, item_len);
        len += item_len;
    }
    frm[len++] = 'e';

    uint8_t hdr[24];
    memcpy(hdr, BCZ_MAGIC, 4);
    wr16(hdr + 4, BCZ_VERSION);
    wr16(hdr + 6, 0);
    wr32(hdr + 8, frames);
    wr32(hdr + 12, BCZ_MAX_NODES);
    wr32(hdr + 16, 0);
    wr32(hdr + 20, crc32_ieee(hdr, 20));
    if (fwrite(hdr, 1, sizeof(hdr), fp) != sizeof(hdr)) {
        free(frm); fclose(fp); remove(path); return 1;
    }

    uint32_t fcrc = crc32_ieee(frm, len);
    uint8_t fh[20];
    memcpy(fh, BCZ_FRAM_MAGIC, 4);
    wr16(fh + 4, 0);
    wr16(fh + 6, 0);
    wr32(fh + 8, (uint32_t)len);
    wr32(fh + 12, (uint32_t)len);
    wr32(fh + 16, fcrc);
    for (uint32_t f = 0; f < frames; f++) {
        if (fwrite(fh, 1, sizeof(fh), fp) != sizeof(fh) ||
            fwrite(frm, 1, len, fp) != len) {
            free(frm); fclose(fp); remove(path); return 1;
        }
    }
    free(frm);
    if (fclose(fp) != 0) { remove(path); return 1; }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0, total_nodes = 0;
    int rc = decode_file(path, 1, &total_bytes, &total_nodes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);

    if (rc != 0) return 1;
    double sec = (double)(t1.tv_sec - t0.tv_sec) +
                 (double)(t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"nodes\":%llu,"
           "\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes,
           (unsigned long long)total_nodes, sec, mb_s);
    return 0;
}

/* ---------------- entry point ------------------------------------------- */

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        return decode_file(argv[2], 0, NULL, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    fprintf(stderr, "usage: bencodez <decode file|bench>\n");
    return 2;
}
