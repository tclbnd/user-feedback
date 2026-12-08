#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MAX_FRM_BYTES 1048576u
#define MAX_DEPTH 64
#define MAX_ITEMS_HARD 65536u
#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

/* ---------------------------------------------------------------------------
 * CRC32 (IEEE) lookup table.  Standard reflected polynomial 0xEDB88320.
 * ------------------------------------------------------------------------- */
static uint32_t crc_tab[256];
static int crc_tab_ready = 0;

static void crc_init(void) {
    if (crc_tab_ready) return;
    for (uint32_t i = 0; i < 256u; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++)
            c = (c >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(c & 1u)));
        crc_tab[i] = c;
    }
    crc_tab_ready = 1;
}

static uint32_t crc32_buf(const uint8_t *d, size_t n) {
    crc_init();
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++)
        c = crc_tab[(c ^ d[i]) & 0xFFu] ^ (c >> 8);
    return ~c;
}

/* One pass computing both the frame CRC and the running FNV-1a digest. */
static uint32_t crc_fnv_buf(const uint8_t *d, size_t n, uint64_t *hash) {
    crc_init();
    uint32_t c = 0xFFFFFFFFu;
    uint64_t h = *hash;
    for (size_t i = 0; i < n; i++) {
        uint8_t b = d[i];
        c = crc_tab[(c ^ b) & 0xFFu] ^ (c >> 8);
        h ^= b;
        h *= FNV_PRIME;
    }
    *hash = h;
    return ~c;
}

/* ---------------------------------------------------------------------------
 * Little-endian (container) and big-endian (payload) readers.
 * ------------------------------------------------------------------------- */
static uint16_t rd16le(const uint8_t *p) { return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8)); }
static uint32_t rd32le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16le(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint64_t rd_be(const uint8_t *p, size_t w) {
    uint64_t v = 0;
    for (size_t i = 0; i < w; i++) v = (v << 8) | (uint64_t)p[i];
    return v;
}

/* ---------------------------------------------------------------------------
 * Strict UTF-8 validation (RFC 3629): no overlong forms, no surrogates,
 * no code points above U+10FFFF, no truncated sequences, no stray
 * continuation bytes.
 * ------------------------------------------------------------------------- */
static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t b = s[i];
        if (b < 0x80u) { i++; continue; }
        if (b >= 0xC2u && b <= 0xDFu) {
            if (n - i < 2u) return 0;
            if ((s[i + 1] & 0xC0u) != 0x80u) return 0;
            i += 2;
        } else if (b >= 0xE0u && b <= 0xEFu) {
            if (n - i < 3u) return 0;
            uint8_t b1 = s[i + 1], b2 = s[i + 2];
            if ((b1 & 0xC0u) != 0x80u || (b2 & 0xC0u) != 0x80u) return 0;
            if (b == 0xE0u && b1 < 0xA0u) return 0;      /* overlong */
            if (b == 0xEDu && b1 >= 0xA0u) return 0;     /* U+D800..U+DFFF */
            i += 3;
        } else if (b >= 0xF0u && b <= 0xF4u) {
            if (n - i < 4u) return 0;
            uint8_t b1 = s[i + 1], b2 = s[i + 2], b3 = s[i + 3];
            if ((b1 & 0xC0u) != 0x80u || (b2 & 0xC0u) != 0x80u || (b3 & 0xC0u) != 0x80u) return 0;
            if (b == 0xF0u && b1 < 0x90u) return 0;      /* overlong */
            if (b == 0xF4u && b1 >= 0x90u) return 0;     /* > U+10FFFF */
            i += 4;
        } else {
            return 0;                                    /* 0x80-0xC1, 0xF5-0xFF */
        }
    }
    return 1;
}

/* ---------------------------------------------------------------------------
 * IEEE half <-> float helpers.
 * ------------------------------------------------------------------------- */
static uint32_t f16_to_f32_bits(uint16_t h) {
    uint32_t sign = ((uint32_t)h & 0x8000u) << 16;
    uint32_t exp = ((uint32_t)h >> 10) & 0x1Fu;
    uint32_t frac = (uint32_t)h & 0x3FFu;
    if (exp == 0u) {
        if (frac == 0u) return sign;
        int e = -14;
        uint32_t m = frac;
        while ((m & 0x400u) == 0u) { m <<= 1; e--; }
        m &= 0x3FFu;
        return sign | ((uint32_t)(e + 127) << 23) | (m << 13);
    }
    if (exp == 31u) return sign | 0x7F800000u | (frac << 13);
    return sign | ((uint32_t)((int)exp - 15 + 127) << 23) | (frac << 13);
}

/* Round-to-nearest-even float32 -> float16.  Used only to test whether a
 * finite float32 value is exactly representable in half precision. */
static uint16_t f32_to_f16(uint32_t x) {
    uint16_t sign = (uint16_t)((x >> 16) & 0x8000u);
    uint32_t exp = (x >> 23) & 0xFFu;
    uint32_t frac = x & 0x7FFFFFu;
    if (exp == 0xFFu) return (uint16_t)(sign | (frac ? 0x7E00u : 0x7C00u));
    if (exp == 0u) return sign; /* float subnormals underflow to half zero */
    int e = (int)exp - 127;
    int he = e + 15;
    if (he >= 31) return (uint16_t)(sign | 0x7C00u);
    if (he <= 0) {
        int shift = -e - 1;
        if (shift > 24) return sign;
        uint32_t m = frac | 0x800000u;
        uint32_t k = m >> shift;
        uint32_t rem = m & ((1u << shift) - 1u);
        uint32_t halfway = 1u << (shift - 1);
        if (rem > halfway || (rem == halfway && (k & 1u))) k++;
        if (k >= 1024u) return (uint16_t)(sign | 0x0400u);
        return (uint16_t)(sign | k);
    }
    uint32_t keep = frac >> 13;
    uint32_t rem = frac & 0x1FFFu;
    if (rem > 0x1000u || (rem == 0x1000u && (keep & 1u))) {
        keep++;
        if (keep == 0x400u) {
            keep = 0;
            he++;
            if (he >= 31) return (uint16_t)(sign | 0x7C00u);
        }
    }
    return (uint16_t)(sign | ((uint16_t)he << 10) | (uint16_t)keep);
}

/* ---------------------------------------------------------------------------
 * Strict LZ77 decoder.  Returns 1 on success, 0 on any malformed stream.
 * ------------------------------------------------------------------------- */
static int lz77_expand(const uint8_t *src, size_t slen, uint8_t *dst, size_t dlen) {
    size_t sp = 0, dp = 0;
    int done = 0;
    while (dp < dlen) {
        if (sp >= slen) return 0;
        uint8_t ctrl = src[sp++];
        for (int bit = 0; bit < 8; bit++) {
            if (dp >= dlen) {
                /* Output complete: every remaining control bit must be zero. */
                if ((ctrl >> bit) != 0u) return 0;
                done = 1;
                break;
            }
            if ((ctrl >> bit) & 1u) {
                if (slen - sp < 2u) return 0;
                uint16_t tok = (uint16_t)((uint16_t)src[sp] | ((uint16_t)src[sp + 1] << 8));
                sp += 2;
                size_t dist = (size_t)(tok >> 4);
                size_t len = (size_t)(tok & 0xFu) + 3u;
                if (dist < 1u || dist > 2048u) return 0;
                if (dist > dp) return 0;
                if (dp + len > dlen) return 0;
                for (size_t k = 0; k < len; k++) dst[dp + k] = dst[dp - dist + k];
                dp += len;
            } else {
                if (sp >= slen) return 0;
                dst[dp++] = src[sp++];
            }
        }
        if (done) break;
    }
    if (sp != slen) return 0; /* extra input bytes */
    return 1;
}

/* ---------------------------------------------------------------------------
 * Deterministic-CBOR subset parser.  Iterative (explicit stack) so that
 * deeply nested input can never overflow the C call stack.
 * Returns NULL on success, otherwise a static error-code string.
 * ------------------------------------------------------------------------- */
typedef struct {
    uint32_t remaining;   /* unparsed child slots (maps count keys + values) */
    int is_map;
    int next_is_key;
    int has_prev;
    size_t prev_off;
    size_t prev_len;
} Ctx;

static const char *parse_payload(const uint8_t *s, size_t n, uint32_t max_items,
                                 uint64_t *items_total) {
    Ctx st[MAX_DEPTH];
    int depth = 0;
    size_t pos = 0;
    uint64_t items = 0;
    int top_done = 0;

    while (1) {
        /* Unwind any containers that have received all their children. */
        while (depth > 0 && st[depth - 1].remaining == 0u) {
            depth--;
            if (depth == 0) {
                top_done = 1;
            } else {
                Ctx *par = &st[depth - 1];
                par->remaining--;
                if (par->is_map) par->next_is_key ^= 1;
            }
        }
        if (top_done) break;

        if (pos >= n) return "TRUNCATED";

        int is_key = (depth > 0) && st[depth - 1].is_map && st[depth - 1].next_is_key;
        size_t start = pos;
        uint8_t ib = s[pos++];
        uint8_t mt = (uint8_t)(ib >> 5);
        uint8_t ai = (uint8_t)(ib & 0x1Fu);

        if (ai >= 28u && ai <= 30u) return "BAD_AI";
        if (ai == 31u) {
            if (mt >= 2u && mt <= 5u) return "INDEFINITE";
            if (mt == 7u) return "BAD_BREAK";
            return "BAD_AI";
        }
        if (is_key && !(mt == 0u || mt == 1u || mt == 2u || mt == 3u)) return "BAD_MAP_KEY";
        if (mt == 6u) return "TAG_FORBIDDEN";

        uint64_t val = 0;
        if (mt != 7u) {
            if (ai < 24u) {
                val = ai;
            } else {
                size_t width = (size_t)1u << (ai - 24u);
                if (width > n - pos) return "TRUNCATED";
                val = rd_be(s + pos, width);
                uint64_t minv = (width == 1u) ? 24u
                              : (width == 2u) ? 256u
                              : (width == 4u) ? 65536u
                              : 4294967296ULL;
                if (val < minv) return "NON_SHORTEST";
                pos += width;
            }
        }

        items++;
        if (items > max_items) return "ITEM_LIMIT";

        if (mt == 7u) {
            if (ai <= 19u) return "SIMPLE_FORBIDDEN";
            if (ai == 23u) return "UNDEFINED_FORBIDDEN";
            if (ai == 24u) return "SIMPLE_FORBIDDEN";
            if (ai == 20u || ai == 21u || ai == 22u) {
                /* false / true / null: complete simple value, no payload. */
            } else if (ai == 25u) {
                if (n - pos < 2u) return "TRUNCATED";
                uint16_t h = (uint16_t)rd_be(s + pos, 2);
                pos += 2;
                if ((h & 0x7C00u) == 0x7C00u && (h & 0x03FFu) != 0u) {
                    if (h != 0x7E00u) return "BAD_NAN";
                }
            } else if (ai == 26u) {
                if (n - pos < 4u) return "TRUNCATED";
                uint32_t u = (uint32_t)rd_be(s + pos, 4);
                pos += 4;
                if ((u & 0x7F800000u) == 0x7F800000u && (u & 0x007FFFFFu) != 0u) return "BAD_NAN";
                if (f16_to_f32_bits(f32_to_f16(u)) == u) return "BAD_FLOAT";
            } else { /* ai == 27 */
                if (n - pos < 8u) return "TRUNCATED";
                uint64_t u = rd_be(s + pos, 8);
                pos += 8;
                if ((u & 0x7FF0000000000000ULL) == 0x7FF0000000000000ULL &&
                    (u & 0x000FFFFFFFFFFFFFULL) != 0ULL) return "BAD_NAN";
                double d;
                memcpy(&d, &u, sizeof(d));
                if ((double)(float)d == d) return "BAD_FLOAT";
            }
        } else if (mt == 0u) {
            /* unsigned integer, any uint64 value is accepted */
        } else if (mt == 1u) {
            if (val > 9223372036854775807ULL) return "INT_RANGE";
        } else if (mt == 2u || mt == 3u) {
            if (val > (uint64_t)(n - pos)) return "TRUNCATED";
            if (mt == 3u && !utf8_valid(s + pos, (size_t)val)) return "BAD_UTF8";
            pos += (size_t)val;
        } else if (mt == 4u) {
            if (val > (uint64_t)max_items) return "ITEM_LIMIT";
            if (depth >= MAX_DEPTH) return "DEPTH_LIMIT";
            Ctx *c = &st[depth++];
            c->remaining = (uint32_t)val;
            c->is_map = 0;
            c->next_is_key = 0;
            c->has_prev = 0;
            c->prev_off = 0;
            c->prev_len = 0;
            continue;
        } else { /* mt == 5 */
            if (val > (uint64_t)max_items) return "ITEM_LIMIT";
            if (depth >= MAX_DEPTH) return "DEPTH_LIMIT";
            Ctx *c = &st[depth++];
            c->remaining = (uint32_t)(val * 2u);
            c->is_map = 1;
            c->next_is_key = 1;
            c->has_prev = 0;
            c->prev_off = 0;
            c->prev_len = 0;
            continue;
        }

        /* Leaf item complete.  Enforce map key byte-order invariants. */
        if (is_key) {
            Ctx *m = &st[depth - 1];
            size_t klen = pos - start;
            if (m->has_prev) {
                const uint8_t *a = s + m->prev_off;
                const uint8_t *b = s + start;
                size_t alen = m->prev_len, blen = klen;
                size_t minlen = alen < blen ? alen : blen;
                int c = minlen ? memcmp(a, b, minlen) : 0;
                if (c > 0) return "MAP_ORDER";
                if (c == 0 && klen <= m->prev_len) return "MAP_ORDER";
            }
            m->has_prev = 1;
            m->prev_off = start;
            m->prev_len = klen;
        }

        if (depth > 0) {
            Ctx *par = &st[depth - 1];
            par->remaining--;
            if (par->is_map) par->next_is_key ^= 1;
        } else {
            top_done = 1;
        }
    }

    if (pos != n) return "TRAILING_ITEM";
    *items_total += items;
    return NULL;
}

/* ---------------------------------------------------------------------------
 * Container decoding.  Reads the file incrementally; never holds more than
 * two MAX_FRM_BYTES buffers (compressed + decompressed) at once.
 * ------------------------------------------------------------------------- */
static int decode_stream(FILE *fp, int silent, uint64_t *out_bytes) {
    uint8_t hdr[24];
    const char *err = NULL;
    uint8_t *cbuf = NULL;
    uint8_t *rbuf = NULL;
    uint32_t frame_count = 0, max_items = 0, flags = 0;
    uint64_t total_items = 0, total_bytes = 0, digest = FNV_OFFSET;

    if (fread(hdr, 1, sizeof(hdr), fp) != sizeof(hdr)) {
        err = "TRUNCATED";
        goto done;
    }
    if (memcmp(hdr, "CBZ4", 4) != 0) { err = "BAD_MAGIC"; goto done; }
    if (rd16le(hdr + 4) != 4u) { err = "BAD_VERSION"; goto done; }
    flags = rd16le(hdr + 6);
    if ((flags & ~1u) != 0u) { err = "BAD_FLAGS"; goto done; }
    frame_count = rd32le(hdr + 8);
    if (frame_count < 1u || frame_count > 4096u) { err = "BAD_HEADER"; goto done; }
    max_items = rd32le(hdr + 12);
    if (max_items < 1u || max_items > MAX_ITEMS_HARD) { err = "BAD_HEADER"; goto done; }
    if (rd32le(hdr + 16) != 0u) { err = "BAD_HEADER"; goto done; }
    if (rd32le(hdr + 20) != crc32_buf(hdr, 20)) { err = "BAD_CRC"; goto done; }

    cbuf = (uint8_t *)malloc(MAX_FRM_BYTES);
    rbuf = (uint8_t *)malloc(MAX_FRM_BYTES);
    if (!cbuf || !rbuf) { err = "OOM"; goto done; }

    for (uint32_t f = 0; f < frame_count; f++) {
        uint8_t fh[20];
        if (fread(fh, 1, sizeof(fh), fp) != sizeof(fh)) { err = "TRUNCATED"; goto done; }
        if (memcmp(fh, "CFRM", 4) != 0) { err = "BAD_FRAME_MAGIC"; goto done; }
        uint16_t codec = rd16le(fh + 4);
        if (codec > 1u || (codec == 1u && (flags & 1u) == 0u)) { err = "BAD_CODEC"; goto done; }
        if (rd16le(fh + 6) != 0u) { err = "BAD_FRAME_HEADER"; goto done; }
        uint32_t clen = rd32le(fh + 8);
        uint32_t ulen = rd32le(fh + 12);
        if (clen < 1u || clen > MAX_FRM_BYTES || ulen < 1u || ulen > MAX_FRM_BYTES) {
            err = "BAD_LENGTH"; goto done;
        }
        if (codec == 0u && clen != ulen) { err = "BAD_LENGTH"; goto done; }
        if (ulen > clen * 32u) { err = "BOMB_LIMIT"; goto done; }

        if (codec == 0u) {
            if (fread(rbuf, 1, clen, fp) != clen) { err = "TRUNCATED"; goto done; }
        } else {
            if (fread(cbuf, 1, clen, fp) != clen) { err = "TRUNCATED"; goto done; }
            if (!lz77_expand(cbuf, clen, rbuf, ulen)) { err = "BAD_LZ"; goto done; }
        }
        const uint8_t *raw = rbuf;

        if (crc_fnv_buf(raw, ulen, &digest) != rd32le(fh + 16)) { err = "BAD_CRC"; goto done; }

        uint64_t frame_items = 0;
        const char *perr = parse_payload(raw, ulen, max_items, &frame_items);
        if (perr) { err = perr; goto done; }
        total_items += frame_items;
        total_bytes += ulen;
    }

    /* No bytes may follow the final frame. */
    {
        int c = fgetc(fp);
        if (c != EOF) { err = "TRAILING_DATA"; goto done; }
        if (ferror(fp)) { err = "IO_ERROR"; goto done; }
    }

done:
    free(cbuf);
    free(rbuf);
    if (err) {
        if (!silent) printf("{\"ok\":false,\"error\":\"%s\"}\n", err);
        return 1;
    }
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"frames\":%u,\"items\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               frame_count, (unsigned long long)total_items, (unsigned long long)total_bytes,
               (unsigned long long)digest);
    }
    return 0;
}

static int decode_path(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    int rc = decode_stream(fp, silent, out_bytes);
    fclose(fp);
    return rc;
}

/* ---------------------------------------------------------------------------
 * Benchmark: a ~32 MiB multi-frame container of valid deterministic CBOR.
 * ------------------------------------------------------------------------- */
static int run_bench(void) {
    const char *path = "bench_tmp.cbz";
    const uint32_t frames = 66u;
    const uint32_t records = 512u;
    const uint32_t blob_len = 1000u;
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;

    size_t cap = 600000;
    uint8_t *body = (uint8_t *)malloc(cap);
    if (!body) { fclose(fp); return 1; }
    size_t len = 0;
    body[len++] = 0x99u;               /* array(512) */
    body[len++] = (uint8_t)(records >> 8);
    body[len++] = (uint8_t)(records & 0xFFu);
    for (uint32_t i = 0; i < records; i++) {
        body[len++] = 0xA3u;           /* map(3) */
        body[len++] = 0x61u; body[len++] = 'a';
        body[len++] = 0x1Au;           /* uint32 */
        body[len++] = 0x00u; body[len++] = 0x01u;
        body[len++] = (uint8_t)(i >> 8); body[len++] = (uint8_t)i;
        body[len++] = 0x61u; body[len++] = 'b';
        body[len++] = 0x59u;           /* bytes(1000) */
        body[len++] = (uint8_t)(blob_len >> 8);
        body[len++] = (uint8_t)(blob_len & 0xFFu);
        for (uint32_t k = 0; k < blob_len; k++) body[len++] = (uint8_t)(k * 29u + i);
        body[len++] = 0x61u; body[len++] = 'c';
        body[len++] = 0xF9u; body[len++] = 0x38u; body[len++] = 0x00u; /* half 0.5 */
    }

    uint8_t hdr[24];
    memcpy(hdr, "CBZ4", 4);
    wr16le(hdr + 4, 4); wr16le(hdr + 6, 0);
    wr32le(hdr + 8, frames);
    wr32le(hdr + 12, 65536u);
    wr32le(hdr + 16, 0);
    wr32le(hdr + 20, crc32_buf(hdr, 20));
    fwrite(hdr, 1, sizeof(hdr), fp);

    uint8_t fh[20];
    memcpy(fh, "CFRM", 4);
    wr16le(fh + 4, 0); wr16le(fh + 6, 0);
    wr32le(fh + 8, (uint32_t)len);
    wr32le(fh + 12, (uint32_t)len);
    wr32le(fh + 16, crc32_buf(body, len));
    for (uint32_t f = 0; f < frames; f++) {
        fwrite(fh, 1, sizeof(fh), fp);
        fwrite(body, 1, len, fp);
    }
    free(body);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = decode_path(path, 1, &total_bytes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) return decode_path(argv[2], 0, NULL);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: cborz <decode file|bench>\n");
    return 2;
}
