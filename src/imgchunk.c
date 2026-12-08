#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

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

static uint32_t crc32_update(uint32_t crc, const uint8_t *buf, size_t len) {
    uint32_t c = crc ^ 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) c = crc32_table[(c ^ buf[i]) & 0xFFu] ^ (c >> 8);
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

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static uint8_t paeth_pred(uint8_t a, uint8_t b, uint8_t c) {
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
    uint8_t *data;
    size_t len;
    size_t cap;
} Buf;

static int buf_push(Buf *b, const uint8_t *src, size_t n) {
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 4096;
        while (nc < b->len + n) nc *= 2;
        uint8_t *p = (uint8_t *)realloc(b->data, nc);
        if (!p) return 0;
        b->data = p;
        b->cap = nc;
    }
    if (n) memcpy(b->data + b->len, src, n);
    b->len += n;
    return 1;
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

static int compress_simple(const uint8_t *raw, uint32_t raw_len, Buf *out) {
    uint8_t hdr[8] = {0};
    wr_be32(hdr, raw_len);
    if (!buf_push(out, hdr, 8)) return 0;
    uint64_t bitbuf = 0;
    int nbits = 0;
    for (uint32_t i = 0; i < raw_len; i++) {
        bitbuf |= ((uint64_t)raw[i] << (nbits + 1));
        nbits += 9;
        while (nbits >= 8) {
            uint8_t b = (uint8_t)(bitbuf & 0xFFu);
            if (!buf_push(out, &b, 1)) return 0;
            bitbuf >>= 8;
            nbits -= 8;
        }
    }
    if (nbits > 0) {
        uint8_t b = (uint8_t)(bitbuf & 0xFFu);
        if (!buf_push(out, &b, 1)) return 0;
    }
    return 1;
}

static int encode_raw(uint32_t w, uint32_t h, uint8_t ct, const uint8_t *px,
                      const uint8_t *plte, uint32_t plte_len, const char *out_path) {
    int bpp = bpp_for_color(ct);
    if (!bpp || !w || !h) return 0;
    size_t stride = (size_t)w * (size_t)bpp;
    size_t raw_len = (size_t)h * (1 + stride);
    uint8_t *filt = (uint8_t *)malloc(raw_len);
    if (!filt) return 0;
    for (uint32_t y = 0; y < h; y++) {
        uint8_t *dst = filt + (size_t)y * (1 + stride);
        dst[0] = 0;
        memcpy(dst + 1, px + (size_t)y * stride, stride);
    }
    Buf comp = {NULL, 0, 0};
    int ok = compress_simple(filt, (uint32_t)raw_len, &comp);
    free(filt);
    if (!ok) { free(comp.data); return 0; }
    FILE *fp = fopen(out_path, "wb");
    if (!fp) { free(comp.data); return 0; }
    ok = (fwrite(PNX_MAGIC, 1, 8, fp) == 8);
    uint8_t ihdr[17] = {0};
    wr_be32(ihdr, w);
    wr_be32(ihdr + 4, h);
    ihdr[8] = 8;
    ihdr[9] = ct;
    if (ok) ok = write_chunk(fp, "IHDR", ihdr, 17);
    if (ok && plte && plte_len) ok = write_chunk(fp, "PLTE", plte, plte_len);
    if (ok) ok = write_chunk(fp, "IDAT", comp.data, (uint32_t)comp.len);
    if (ok) ok = write_chunk(fp, "IEND", NULL, 0);
    fclose(fp);
    free(comp.data);
    return ok;
}

static int decode_file_buf(const uint8_t *buf, size_t len, FILE *dump_fp, int verbose_bench) {
    if (len < 8 || memcmp(buf, PNX_MAGIC, 8) != 0) {
        if (!verbose_bench) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    size_t off = 8;
    uint32_t w = 0, h = 0, chunks = 0, idat_chunks = 0, meta_count = 0;
    uint8_t ct = 0;
    const uint8_t *idat_ptr = NULL;
    size_t idat_len = 0;
    int seen_ihdr = 0;

    while (off + 12 <= len) {
        uint32_t clen = rd_be32(buf + off);
        const uint8_t *ctype = buf + off + 4;
        const uint8_t *cdata = buf + off + 8;
        off += 12 + (size_t)clen;
        chunks++;
        if (memcmp(ctype, "IHDR", 4) == 0) {
            w = rd_be32(cdata);
            h = rd_be32(cdata + 4);
            ct = cdata[9];
            seen_ihdr = 1;
        } else if (memcmp(ctype, "IDAT", 4) == 0) {
            idat_ptr = cdata;
            idat_len = clen;
            idat_chunks++;
        } else if (memcmp(ctype, "IEND", 4) == 0) {
            break;
        } else if (memcmp(ctype, "PLTE", 4) == 0 || memcmp(ctype, "tRNS", 4) == 0) {
            /* accepted */
        } else if (memcmp(ctype, "meta", 4) == 0) {
            meta_count++;
        } else if (ctype[0] >= 'a' && ctype[0] <= 'z') {
            if (!verbose_bench) printf("{\"ok\":false,\"error\":\"BAD_CHUNK\"}\n");
            return 1;
        }
    }

    if (!seen_ihdr || !idat_ptr || idat_len < 8) {
        if (!verbose_bench) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
        return 1;
    }

    int bpp = bpp_for_color(ct);
    if (!bpp) {
        if (!verbose_bench) printf("{\"ok\":false,\"error\":\"BAD_HEADER\"}\n");
        return 1;
    }
    uint32_t decl_raw = rd_be32(idat_ptr);
    uint8_t *raw = (uint8_t *)malloc(decl_raw ? decl_raw : 1);
    if (!raw) return 1;

    const uint8_t *bs = idat_ptr + 8;
    size_t bslen = idat_len - 8;
    size_t bitpos = 0;
    size_t out_pos = 0;
    while (out_pos < decl_raw && (bitpos >> 3) < bslen) {
        int flag = (bs[bitpos >> 3] >> (bitpos & 7)) & 1;
        bitpos++;
        if (flag == 0) {
            uint32_t v = 0;
            for (int b = 0; b < 8; b++) {
                v |= (uint32_t)((bs[bitpos >> 3] >> (bitpos & 7)) & 1) << b;
                bitpos++;
            }
            raw[out_pos++] = (uint8_t)v;
        } else {
            uint32_t dist_m1 = 0, len_m3 = 0;
            for (int b = 0; b < 15; b++) {
                dist_m1 |= (uint32_t)((bs[bitpos >> 3] >> (bitpos & 7)) & 1) << b;
                bitpos++;
            }
            for (int b = 0; b < 8; b++) {
                len_m3 |= (uint32_t)((bs[bitpos >> 3] >> (bitpos & 7)) & 1) << b;
                bitpos++;
            }
            uint32_t dist = dist_m1 + 1u;
            uint32_t mlen = len_m3 + 3u;
            for (uint32_t k = 0; k < mlen; k++) {
                raw[out_pos] = raw[out_pos - dist];
                out_pos++;
            }
        }
    }

    uint32_t stride = w * (uint32_t)bpp;
    uint8_t *pixels = (uint8_t *)malloc((size_t)h * (size_t)stride);
    uint8_t *copy2 = (uint8_t *)malloc((size_t)h * (size_t)stride);
    if (!pixels || !copy2) { free(raw); free(pixels); free(copy2); return 1; }

    for (uint32_t y = 0; y < h; y++) {
        const uint8_t *src = raw + (size_t)y * (1 + stride);
        uint8_t f = src[0];
        uint8_t *dst = pixels + (size_t)y * stride;
        const uint8_t *prv = (y > 0) ? (pixels + (size_t)(y - 1) * stride) : NULL;
        for (uint32_t x = 0; x < stride; x++) {
            uint8_t a = (x >= (uint32_t)bpp) ? dst[x - bpp] : 0;
            uint8_t b = prv ? prv[x] : 0;
            uint8_t c = (prv && x >= (uint32_t)bpp) ? prv[x - bpp] : 0;
            uint8_t v = src[1 + x];
            if (f == 1) dst[x] = (uint8_t)(v + a);
            else if (f == 2) dst[x] = (uint8_t)(v + b);
            else if (f == 3) dst[x] = (uint8_t)(v + (((int)a + (int)b) >> 1));
            else if (f == 4) dst[x] = (uint8_t)(v + paeth_pred(a, b, c));
            else dst[x] = v;
        }
    }
    memcpy(copy2, pixels, (size_t)h * stride);
    uint64_t digest = fnv1a_update(14695981039346656037ULL, copy2, (size_t)h * stride);
    if (dump_fp) fwrite(copy2, 1, (size_t)h * stride, dump_fp);
    if (!verbose_bench) {
        printf("{\"ok\":true,\"width\":%u,\"height\":%u,\"color_type\":%u,\"raw_bytes\":%" PRIu64
               ",\"chunks\":%u,\"idat_chunks\":%u,\"meta_count\":%u,\"pixel_digest\":\"%016" PRIx64 "\"}\n",
               w, h, ct, (uint64_t)h * stride, chunks, idat_chunks, meta_count, digest);
    }
    free(copy2);
    free(pixels);
    free(raw);
    return 0;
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

int main(int argc, char **argv) {
    crc32_init();
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        uint32_t bytes = 32u * 1024u * 1024u;
        if (argc >= 4 && strcmp(argv[2], "--bytes") == 0) bytes = (uint32_t)strtoul(argv[3], NULL, 10);
        uint32_t w = 1024, h = bytes / (1024u * 4u);
        uint8_t *px = (uint8_t *)calloc((size_t)w * h * 4, 1);
        if (!px) return 1;
        encode_raw(w, h, 6, px, NULL, 0, "bench_tmp.pnx");
        free(px);
        size_t flen = 0;
        uint8_t *fbuf = read_entire_file("bench_tmp.pnx", &flen);
        remove("bench_tmp.pnx");
        if (!fbuf) return 1;
        double t0 = now_sec();
        for (int r = 0; r < 2; r++) decode_file_buf(fbuf, flen, NULL, 1);
        double dt = now_sec() - t0;
        free(fbuf);
        struct rusage ru;
        getrusage(RUSAGE_SELF, &ru);
        double mb_s = (dt > 1e-9) ? ((double)w * h * 4 / (1024.0 * 1024.0)) / dt : 9999.0;
        printf("{\"ok\":true,\"raw_bytes\":%" PRIu64 ",\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%ld}\n",
               (uint64_t)w * h * 4, dt, mb_s, ru.ru_maxrss);
        return 0;
    }
    if (strcmp(argv[1], "encode") == 0 && argc >= 7) {
        uint32_t w = (uint32_t)strtoul(argv[2], NULL, 10);
        uint32_t h = (uint32_t)strtoul(argv[3], NULL, 10);
        uint8_t ct = (uint8_t)strtoul(argv[4], NULL, 10);
        size_t plen = 0;
        uint8_t *px = read_entire_file(argv[5], &plen);
        if (!px) return 1;
        uint8_t *plte = NULL;
        size_t plte_len = 0;
        if (argc >= 9 && strcmp(argv[7], "--plte") == 0) plte = read_entire_file(argv[8], &plte_len);
        int ok = encode_raw(w, h, ct, px, plte, (uint32_t)plte_len, argv[6]);
        free(px);
        free(plte);
        if (!ok) return 1;
        printf("{\"ok\":true,\"width\":%u,\"height\":%u,\"color_type\":%u}\n", w, h, ct);
        return 0;
    }
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) {
        const char *dump = (argc >= 5 && strcmp(argv[3], "--dump") == 0) ? argv[4] : NULL;
        size_t flen = 0;
        uint8_t *fbuf = read_entire_file(argv[2], &flen);
        if (!fbuf) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
        FILE *dfp = dump ? fopen(dump, "wb") : NULL;
        int rc = decode_file_buf(fbuf, flen, dfp, 0);
        if (dfp) fclose(dfp);
        free(fbuf);
        return rc;
    }
    return 2;
}
