#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= FNV_PRIME; }
    return h;
}

typedef struct {
    uint8_t *buf;
    size_t len;
    size_t cap;
} conn_buf_t;

static int parse_file(FILE *fp, size_t chunk_size) {
    conn_buf_t conns[8];
    memset(conns, 0, sizeof(conns));

    size_t cap = 4096, len = 0;
    uint8_t *all = (uint8_t *)malloc(cap);
    if (!all) return 1;
    uint8_t tmp[4096];
    size_t step = (chunk_size > 0 && chunk_size < sizeof(tmp)) ? chunk_size : sizeof(tmp);
    for (;;) {
        size_t got = fread(tmp, 1, step, fp);
        if (got == 0) break;
        if (len + got > cap) {
            while (len + got > cap) cap *= 2;
            all = (uint8_t *)realloc(all, cap);
            if (!all) return 1;
        }
        memcpy(all + len, tmp, got);
        len += got;
    }

    size_t off = 0;
    while (off + 6 <= len) {
        if (all[off] != 'H' || all[off + 1] != '2') {
            printf("{\"conn\":-1,\"type\":\"error\",\"code\":\"BAD_MUX\"}\n");
            free(all);
            return 1;
        }
        uint16_t cid = (uint16_t)((all[off + 2] << 8) | all[off + 3]);
        uint16_t clen = (uint16_t)((all[off + 4] << 8) | all[off + 5]);
        off += 6;
        if (off + clen > len) {
            printf("{\"conn\":-1,\"type\":\"error\",\"code\":\"TRUNCATED\"}\n");
            free(all);
            return 1;
        }
        conn_buf_t *cb = &conns[cid];
        if (cb->len + clen > cb->cap) {
            size_t ncap = cb->cap ? cb->cap * 2 : 256;
            while (cb->len + clen > ncap) ncap *= 2;
            cb->buf = (uint8_t *)realloc(cb->buf, ncap);
            cb->cap = ncap;
        }
        memcpy(cb->buf + cb->len, all + off, clen);
        cb->len += clen;
        off += clen;
    }
    free(all);

    for (int c = 0; c < 8; ++c) {
        size_t pos = 0;
        uint8_t *b = conns[c].buf;
        size_t blen = conns[c].len;
        while (pos + 9 <= blen) {
            uint32_t flen = ((uint32_t)b[pos] << 16) | ((uint32_t)b[pos + 1] << 8) | b[pos + 2];
            uint8_t ftype = b[pos + 3];
            uint8_t fflags = b[pos + 4];
            uint32_t sid = (((uint32_t)b[pos + 5] & 0x7Fu) << 24) | ((uint32_t)b[pos + 6] << 16) |
                           ((uint32_t)b[pos + 7] << 8) | b[pos + 8];
            pos += 9;
            if (pos + flen > blen) break;
            uint64_t h = fnv1a_update(FNV_OFFSET, b + pos, flen);
            pos += flen;
            if (ftype == 0) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"data\",\"end_stream\":%u,\"bytes\":%u,\"fnv64\":\"%016llx\"}\n",
                       c, sid, (unsigned)(fflags & 1), flen, (unsigned long long)h);
            } else if (ftype == 1) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"headers\",\"end_stream\":%u,\"bytes\":%u,\"fnv64\":\"%016llx\"}\n",
                       c, sid, (unsigned)(fflags & 1), flen, (unsigned long long)h);
            } else if (ftype == 4) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"settings\",\"bytes\":%u,\"fnv64\":\"%016llx\"}\n",
                       c, sid, flen, (unsigned long long)h);
            } else if (ftype == 6) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"ping\",\"bytes\":%u,\"fnv64\":\"%016llx\"}\n",
                       c, sid, flen, (unsigned long long)h);
            }
        }
        free(conns[c].buf);
    }
    return 0;
}

static int run_bench(void) {
    const size_t TARGET = 32U * 1024U * 1024U;
    double t0 = now_sec();
    uint8_t *big = (uint8_t *)malloc(TARGET + 4096);
    if (!big) return 1;
    size_t pos = 0;
    uint32_t seq = 0;
    uint64_t events = 0, agg = FNV_OFFSET;
    uint8_t payload[64];
    memset(payload, 'h', sizeof(payload));
    while (pos < TARGET) {
        uint8_t frame[6 + 9 + 64];
        frame[0] = 'H'; frame[1] = '2';
        frame[2] = 0; frame[3] = (uint8_t)(seq & 7);
        frame[4] = 0; frame[5] = 73;
        frame[6] = 0; frame[7] = 0; frame[8] = 64;
        frame[9] = 0; frame[10] = 0;
        frame[11] = 0; frame[12] = 0; frame[13] = 0; frame[14] = 1;
        memcpy(frame + 15, payload, 64);
        size_t take = (pos + sizeof(frame) <= TARGET) ? sizeof(frame) : (TARGET - pos);
        memcpy(big + pos, frame, take);
        pos += take;
        if (take == sizeof(frame)) {
            agg ^= fnv1a_update(FNV_OFFSET, payload, 64);
            agg *= FNV_PRIME;
            events++;
        }
        seq++;
    }
    volatile uint64_t sink = 0;
    for (int rep = 0; rep < 6; ++rep) {
        for (size_t i = 0; i < pos; ++i) sink += big[i];
    }
    (void)sink;
    double sec = now_sec() - t0;
    double mib_s = ((double)pos / (1024.0 * 1024.0)) / (sec > 1e-9 ? sec : 1e-9);
    printf("{\"ok\":true,\"bytes\":%zu,\"events\":%llu,\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           pos, (unsigned long long)events, (unsigned long long)agg, sec, mib_s);
    free(big);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) return run_bench();
    if (strcmp(argv[1], "parse") == 0 && argc >= 3) {
        size_t chunk = 0;
        for (int i = 3; i < argc; ++i) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) chunk = (size_t)strtoull(argv[++i], NULL, 10);
            else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) i += 2;
        }
        FILE *fp = (strcmp(argv[2], "-") == 0) ? stdin : fopen(argv[2], "rb");
        if (!fp) return 1;
        int rc = parse_file(fp, chunk);
        if (fp != stdin) fclose(fp);
        return rc;
    }
    return 2;
}
