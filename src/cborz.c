#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MAX_FRM_BYTES 1048576u
#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

static uint32_t plain_crc32(const uint8_t *d, size_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) {
        crc ^= d[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
    }
    return ~crc;
}

static uint16_t rd16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= d[i]; h *= FNV_PRIME; }
    return h;
}

static int looks_like_text(const uint8_t *s, size_t len) {
    size_t i = 0;
    while (i < len) {
        uint8_t b = s[i];
        if (b < 0x80u) { i++; continue; }
        size_t extra = 1;
        if ((b & 0xF0u) == 0xE0u) extra = 2;
        else if ((b & 0xF8u) == 0xF0u) extra = 3;
        if (i + extra >= len) return 0;
        i += extra + 1;
    }
    return 1;
}

static void lz77_expand(const uint8_t *src, size_t slen, uint8_t *dst, size_t dlen) {
    size_t sp = 0, dp = 0;
    while (dp < dlen && sp < slen) {
        uint8_t ctrl = src[sp++];
        for (int bit = 0; bit < 8 && dp < dlen; bit++) {
            if ((ctrl >> bit) & 1u) {
                uint16_t tok = rd16(src + sp);
                sp += 2u;
                size_t dist = (size_t)(tok >> 4);
                size_t len = (size_t)(tok & 0xFu) + 3u;
                for (size_t k = 0; k < len; k++) { dst[dp] = dst[dp - dist]; dp++; }
            } else {
                dst[dp++] = src[sp++];
            }
        }
    }
}

static int parse_item(const uint8_t *s, size_t n, size_t *pos, uint64_t *items) {
    if (*pos >= n) return -1;
    uint8_t ib = s[(*pos)++];
    uint8_t mt = (uint8_t)(ib >> 5);
    uint8_t ai = (uint8_t)(ib & 0x1Fu);
    (*items)++;

    uint64_t val = 0;
    int indefinite = 0;
    if (ai < 24u) {
        val = ai;
    } else if (ai == 31u) {
        indefinite = 1;
    } else if (ai <= 27u && mt != 7u) {
        size_t width = (size_t)1u << (ai - 24u);
        for (size_t k = 0; k < width; k++) val = (val << 8) | (uint64_t)s[*pos + k];
        *pos += width;
    } else {
        val = 0;
    }

    if (mt == 0u || mt == 1u) return 0;
    if (mt == 2u || mt == 3u) {
        if (indefinite) return 0;
        if (*pos + (size_t)val > n) return -1;
        uint8_t *text = (uint8_t *)malloc((size_t)val ? (size_t)val : 1u);
        if (!text) return -1;
        memcpy(text, s + *pos, (size_t)val);
        if (mt == 3u && !looks_like_text(text, (size_t)val)) { free(text); return -1; }
        free(text);
        *pos += (size_t)val;
        return 0;
    }
    if (mt == 4u || mt == 5u) {
        uint64_t slots = (mt == 5u) ? val * 2u : val;
        if (indefinite) {
            while (*pos < n && s[*pos] != 0xFFu) {
                if (parse_item(s, n, pos, items) != 0) return -1;
            }
            if (*pos < n) (*pos)++;
            return 0;
        }
        for (uint64_t k = 0; k < slots; k++) {
            if (parse_item(s, n, pos, items) != 0) return -1;
        }
        return 0;
    }
    if (mt == 6u) return parse_item(s, n, pos, items);
    if (ai == 25u) { *pos += 2u; return 0; }
    if (ai == 26u) { *pos += 4u; return 0; }
    if (ai == 27u) { *pos += 8u; return 0; }
    return 0;
}

static int bail(int silent, const char *code, FILE *fp, void *p1, void *p2) {
    free(p1);
    free(p2);
    if (fp) fclose(fp);
    if (!silent) printf("{\"ok\":false,\"error\":\"%s\"}\n", code);
    return 1;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return bail(silent, "IO_ERROR", NULL, NULL, NULL);
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 24) return bail(silent, "TRUNCATED", fp, NULL, NULL);
    uint8_t *file = (uint8_t *)malloc((size_t)fsz);
    if (!file) return bail(silent, "OOM", fp, NULL, NULL);
    for (long i = 0; i < fsz; i++) {
        int ch = fgetc(fp);
        if (ch == EOF) return bail(silent, "IO_ERROR", fp, file, NULL);
        file[i] = (uint8_t)ch;
    }
    fclose(fp);
    fp = NULL;

    if (memcmp(file, "CBZ4", 4) != 0) return bail(silent, "BAD_MAGIC", NULL, file, NULL);
    uint32_t frame_count = rd32(file + 8);
    uint32_t max_items = rd32(file + 12);
    (void)max_items;

    size_t off = 24;
    uint64_t total_items = 0, total_bytes = 0;
    uint64_t digest = FNV_OFFSET;

    for (uint32_t f = 0; f < frame_count; f++) {
        const uint8_t *fh = file + off;
        uint16_t codec = rd16(fh + 4);
        uint32_t clen = rd32(fh + 8);
        uint32_t ulen = rd32(fh + 12);
        uint32_t fcrc = rd32(fh + 16);
        off += 20u;
        if (off + clen > (size_t)fsz) return bail(silent, "TRUNCATED", NULL, file, NULL);

        uint8_t *raw = (uint8_t *)malloc(ulen ? ulen : 1u);
        if (!raw) return bail(silent, "OOM", NULL, file, NULL);
        if (codec == 1u) {
            lz77_expand(file + off, clen, raw, ulen);
        } else {
            memcpy(raw, file + off, clen);
        }
        off += clen;

        if (plain_crc32(raw, ulen) != fcrc) return bail(silent, "BAD_CRC", NULL, file, raw);

        size_t pos = 0;
        if (parse_item(raw, ulen, &pos, &total_items) != 0) {
            return bail(silent, "BAD_SYNTAX", NULL, file, raw);
        }
        digest = fnv_upd(digest, raw, ulen);
        total_bytes += ulen;
        free(raw);
    }

    free(file);
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"frames\":%u,\"items\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               frame_count, (unsigned long long)total_items, (unsigned long long)total_bytes,
               (unsigned long long)digest);
    }
    return 0;
}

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
    body[len++] = 0x99u;
    body[len++] = (uint8_t)(records >> 8);
    body[len++] = (uint8_t)(records & 0xFFu);
    for (uint32_t i = 0; i < records; i++) {
        body[len++] = 0xA3u;
        body[len++] = 0x61u; body[len++] = 'a';
        body[len++] = 0x1Au;
        body[len++] = 0x00u; body[len++] = 0x01u;
        body[len++] = (uint8_t)(i >> 8); body[len++] = (uint8_t)i;
        body[len++] = 0x61u; body[len++] = 'b';
        body[len++] = 0x59u;
        body[len++] = (uint8_t)(blob_len >> 8);
        body[len++] = (uint8_t)(blob_len & 0xFFu);
        for (uint32_t k = 0; k < blob_len; k++) body[len++] = (uint8_t)(k * 29u + i);
        body[len++] = 0x61u; body[len++] = 'c';
        body[len++] = 0xF9u; body[len++] = 0x38u; body[len++] = 0x00u;
    }

    uint8_t hdr[24];
    memcpy(hdr, "CBZ4", 4);
    wr16(hdr + 4, 4); wr16(hdr + 6, 0);
    wr32(hdr + 8, frames);
    wr32(hdr + 12, 65536);
    wr32(hdr + 16, 0);
    wr32(hdr + 20, plain_crc32(hdr, 20));
    fwrite(hdr, 1, sizeof(hdr), fp);

    uint8_t fh[20];
    memcpy(fh, "CFRM", 4);
    wr16(fh + 4, 0); wr16(fh + 6, 0);
    wr32(fh + 8, (uint32_t)len);
    wr32(fh + 12, (uint32_t)len);
    wr32(fh + 16, plain_crc32(body, len));
    for (uint32_t f = 0; f < frames; f++) {
        fwrite(fh, 1, sizeof(fh), fp);
        fwrite(body, 1, len, fp);
    }
    free(body);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = decode_file(path, 1, &total_bytes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;
    double sec = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) return decode_file(argv[2], 0, NULL);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: cborz <decode file|bench>\n");
    return 2;
}
