#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

static inline uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

typedef struct {
    uint8_t *buf;
    size_t len;
    size_t cap;
} chan_buf_t;

static int parse_file(FILE *fp, size_t chunk_size) {
    chan_buf_t chans[8];
    memset(chans, 0, sizeof(chans));

    /* Read entire input into one growing buffer */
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
            uint8_t *nb = (uint8_t *)realloc(all, cap);
            if (!nb) { free(all); return 1; }
            all = nb;
        }
        memcpy(all + len, tmp, got);
        len += got;
    }

    size_t off = 0;
    while (off + 6 <= len) {
        if (all[off] != 'W' || all[off + 1] != 'S') {
            printf("{\"chan\":-1,\"type\":\"error\",\"code\":\"BAD_MUX\"}\n");
            free(all);
            return 1;
        }
        uint16_t cid = (uint16_t)((all[off + 2] << 8) | all[off + 3]);
        uint16_t clen = (uint16_t)((all[off + 4] << 8) | all[off + 5]);
        off += 6;
        if (off + clen > len) {
            printf("{\"chan\":-1,\"type\":\"error\",\"code\":\"TRUNCATED\"}\n");
            free(all);
            return 1;
        }
        /* Naive buffer per channel up to 8 */
        chan_buf_t *cb = &chans[cid];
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
        uint8_t *b = chans[c].buf;
        size_t blen = chans[c].len;
        while (pos + 2 <= blen) {
            uint8_t b0 = b[pos], b1 = b[pos + 1];
            uint8_t opcode = b0 & 0x0F;
            int masked = (b1 >> 7) & 1;
            uint64_t plen = b1 & 0x7F;
            pos += 2;
            if (plen == 126 && pos + 2 <= blen) {
                plen = ((uint64_t)b[pos] << 8) | b[pos + 1];
                pos += 2;
            } else if (plen == 127 && pos + 8 <= blen) {
                plen = 0;
                for (int k = 0; k < 8; ++k) plen = (plen << 8) | b[pos + k];
                pos += 8;
            }
            uint8_t mask[4] = {0, 0, 0, 0};
            if (masked && pos + 4 <= blen) {
                memcpy(mask, b + pos, 4);
                pos += 4;
            }
            if (pos + plen > blen) break;
            uint64_t h = FNV_OFFSET;
            for (uint64_t i = 0; i < plen; ++i) {
                uint8_t v = masked ? (b[pos + i] ^ mask[i & 3]) : b[pos + i];
                h ^= v;
                h *= FNV_PRIME;
            }
            pos += (size_t)plen;
            const char *tname = (opcode == 1) ? "text" : (opcode == 2) ? "binary" : (opcode == 9) ? "ping" : (opcode == 10) ? "pong" : "close";
            if (opcode == 8) {
                printf("{\"chan\":%d,\"type\":\"close\",\"status\":1000,\"bytes\":0,\"fnv64\":\"%016llx\"}\n",
                       c, (unsigned long long)FNV_OFFSET);
            } else {
                printf("{\"chan\":%d,\"type\":\"%s\",\"bytes\":%llu,\"fnv64\":\"%016llx\"}\n",
                       c, tname, (unsigned long long)plen, (unsigned long long)h);
            }
        }
        free(chans[c].buf);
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
    uint64_t events = 0;
    uint64_t agg = FNV_OFFSET;
    while (pos < TARGET) {
        uint8_t payload[64];
        for (int i = 0; i < 64; ++i) payload[i] = (uint8_t)('a' + ((seq + i) % 26));
        uint8_t frame[6 + 2 + 4 + 64];
        frame[0] = 'W'; frame[1] = 'S';
        uint16_t cid = (uint16_t)(seq % 8);
        frame[2] = (uint8_t)(cid >> 8); frame[3] = (uint8_t)(cid & 0xFF);
        frame[4] = 0; frame[5] = 70;
        frame[6] = 0x81; frame[7] = (uint8_t)(0x80 | 64);
        frame[8] = 0x11; frame[9] = 0x22; frame[10] = 0x33; frame[11] = 0x44;
        for (int i = 0; i < 64; ++i) frame[12 + i] = payload[i] ^ frame[8 + (i & 3)];
        size_t take = (pos + sizeof(frame) <= TARGET) ? sizeof(frame) : (TARGET - pos);
        memcpy(big + pos, frame, take);
        pos += take;
        if (take == sizeof(frame)) {
            uint64_t h = fnv1a_update(FNV_OFFSET, payload, 64);
            agg ^= h;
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
    if (argc < 2) {
        fprintf(stderr, "usage: wsstream <parse <file|->|bench>\n");
        return 2;
    }
    if (strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (strcmp(argv[1], "parse") == 0 && argc >= 3) {
        size_t chunk = 0;
        for (int i = 3; i < argc; ++i) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) {
                chunk = (size_t)strtoull(argv[++i], NULL, 10);
            } else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) {
                i += 2;
            }
        }
        FILE *fp = (strcmp(argv[2], "-") == 0) ? stdin : fopen(argv[2], "rb");
        if (!fp) return 1;
        int rc = parse_file(fp, chunk);
        if (fp != stdin) fclose(fp);
        return rc;
    }
    return 2;
}
