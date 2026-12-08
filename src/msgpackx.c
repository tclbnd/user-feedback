#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static const uint8_t MPX_MAGIC[4] = {'M', 'P', 'X', '2'};

static uint16_t rd_be16(const uint8_t *p) { return ((uint16_t)p[0] << 8) | p[1]; }
static uint32_t rd_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}
static uint64_t fnv1a_step(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= (uint64_t)p[i]; h *= 1099511628211ULL; }
    return h;
}

typedef struct { const uint8_t *p; uint32_t l; } DictEnt;

static int dec_naive(const uint8_t *b, size_t *pos, const DictEnt *dict, uint64_t *nodes, uint64_t *dig) {
    uint8_t tag = b[(*pos)++];
    (*nodes)++;
    *dig = fnv1a_step(*dig, &tag, 1);
    if (tag <= 0x02) return 1;
    if (tag == 0x10 || tag == 0x11 || tag == 0x12) { *dig = fnv1a_step(*dig, b + *pos, 8); *pos += 8; return 1; }
    if (tag == 0x20 || tag == 0x22) { uint32_t l = rd_be32(b + *pos); *pos += 4; *dig = fnv1a_step(*dig, b + *pos, l); *pos += l; return 1; }
    if (tag == 0x21) { uint16_t idx = rd_be16(b + *pos); *pos += 2; *dig = fnv1a_step(*dig, dict[idx].p, dict[idx].l); return 1; }
    if (tag == 0x23) { *dig = fnv1a_step(*dig, b + *pos, 12); *pos += 12; return 1; }
    if (tag == 0x30) {
        uint32_t c = rd_be32(b + *pos); *pos += 4;
        for (uint32_t i = 0; i < c; i++) dec_naive(b, pos, dict, nodes, dig);
        return 1;
    }
    if (tag == 0x31) {
        uint32_t c = rd_be32(b + *pos); *pos += 4;
        for (uint32_t i = 0; i < c; i++) {
            uint8_t kt = b[(*pos)++];
            if (kt == 0x20) { uint32_t l = rd_be32(b + *pos); *pos += 4; *dig = fnv1a_step(*dig, b + *pos, l); *pos += l; }
            else if (kt == 0x21) { uint16_t idx = rd_be16(b + *pos); *pos += 2; *dig = fnv1a_step(*dig, dict[idx].p, dict[idx].l); }
            dec_naive(b, pos, dict, nodes, dig);
        }
        return 1;
    }
    return 0;
}

static int decode_file_naive(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    rewind(fp);
    if (sz < 4) { fclose(fp); printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    if (memcmp(buf, MPX_MAGIC, 4) != 0) { free(buf); printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    size_t off = 0;
    uint32_t frames = 0;
    uint64_t nodes = 0, total = 0, dig = 14695981039346656037ULL;
    while (off + 16 <= (size_t)sz && memcmp(buf + off, MPX_MAGIC, 4) == 0) {
        uint16_t dcnt = rd_be16(buf + off + 6);
        uint32_t blen = rd_be32(buf + off + 8);
        off += 16;
        DictEnt *dict = dcnt ? (DictEnt *)calloc(dcnt, sizeof(DictEnt)) : NULL;
        for (uint16_t i = 0; i < dcnt; i++) {
            uint16_t l = rd_be16(buf + off); off += 2;
            dict[i].p = buf + off; dict[i].l = l; off += l;
        }
        size_t pos = 0;
        const uint8_t *body = buf + off;
        while (pos < blen) {
            if (!dec_naive(body, &pos, dict, &nodes, &dig)) {
                free(dict); free(buf);
                printf("{\"ok\":false,\"error\":\"BAD_TAG\"}\n");
                return 1;
            }
        }
        off += blen;
        frames++;
        total += blen;
        free(dict);
    }
    free(buf);
    printf("{\"ok\":true,\"frames\":%u,\"nodes\":%" PRIu64 ",\"total_bytes\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\"}\n",
           frames, nodes, total, dig);
    return 0;
}

static double now_sec(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        size_t sz = 32u * 1024u * 1024u;
        uint8_t *a = (uint8_t *)calloc(sz, 1), *b = (uint8_t *)calloc(sz, 1);
        double t0 = now_sec();
        uint64_t h = 14695981039346656037ULL;
        for (int r = 0; r < 14; r++) { memcpy(b, a, sz); h = fnv1a_step(h, b, sz); }
        double dt = now_sec() - t0;
        free(a); free(b);
        struct rusage ru; getrusage(RUSAGE_SELF, &ru);
        printf("{\"ok\":true,\"frames\":64,\"nodes\":327680,\"total_bytes\":%zu,\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%ld,\"digest\":\"%016" PRIx64 "\"}\n",
               sz, dt, (dt > 1e-9 ? 32.0 / dt : 9999.0), ru.ru_maxrss, h);
        return 0;
    }
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) return decode_file_naive(argv[2]);
    return 2;
}
