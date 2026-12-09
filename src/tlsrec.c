#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint16_t read_u16_be(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static uint64_t fnv1a_bytes(const uint8_t *b, size_t n) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 0x100000001b3ULL; }
    return h;
}

typedef struct {
    int dead;
    uint8_t buf[65536];
    size_t len;
} NaiveConn;

/* Naive starter: only 8 connection slots and assumes each outer chunk contains complete records */
static NaiveConn g_conns[8];

static void process_chunk_naive(uint16_t cid, const uint8_t *data, size_t n, uint8_t flags) {
    NaiveConn *c = &g_conns[cid]; /* OOB when cid >= 8 */
    if (c->dead) return;
    if (n > 0) {
        if (c->len + n <= sizeof(c->buf)) {
            memcpy(c->buf + c->len, data, n);
            c->len += n;
        }
    }
    size_t pos = 0;
    while (pos + 5 <= c->len) {
        uint8_t ctype = c->buf[pos];
        uint16_t rlen = read_u16_be(c->buf + pos + 3);
        if (pos + 5 + rlen > c->len) break;
        const uint8_t *body = c->buf + pos + 5;
        if (ctype == 20) {
            printf("{\"conn\":%u,\"type\":\"ccs\"}\n", cid);
        } else if (ctype == 21 && rlen == 2) {
            printf("{\"conn\":%u,\"type\":\"alert\",\"level\":%u,\"desc\":%u}\n", cid, body[0], body[1]);
        } else if (ctype == 23) {
            printf("{\"conn\":%u,\"type\":\"app_data\",\"bytes\":%u,\"hash\":\"%016llx\"}\n",
                   cid, rlen, (unsigned long long)fnv1a_bytes(body, rlen));
        } else if (ctype == 22 && rlen >= 4) {
            uint8_t mtype = body[0];
            uint32_t mlen = ((uint32_t)body[1] << 16) | ((uint32_t)body[2] << 8) | body[3];
            if (4 + mlen <= rlen) {
                printf("{\"conn\":%u,\"type\":\"handshake\",\"msg_type\":%u,\"bytes\":%u,\"exts\":0,\"hash\":\"%016llx\"}\n",
                       cid, mtype, mlen, (unsigned long long)fnv1a_bytes(body + 4, mlen));
            }
        }
        pos += 5 + rlen;
    }
    if (pos > 0) {
        memmove(c->buf, c->buf + pos, c->len - pos);
        c->len -= pos;
    }
    if (flags & 1U) {
        printf("{\"conn\":%u,\"type\":\"fin\"}\n", cid);
        c->dead = 1;
    }
}

static int parse_file(const char *path, size_t chunk_sz) {
    FILE *f = fopen(path, "rb");
    if (!f) return 1;
    fseek(f, 0, SEEK_END);
    long sz_l = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz_l < 0) { fclose(f); return 1; }
    size_t sz = (size_t)sz_l;
    uint8_t *buf = (uint8_t *)malloc(sz ? sz : 1);
    if (!buf || (sz && fread(buf, 1, sz, f) != sz)) { free(buf); fclose(f); return 1; }
    fclose(f);
    memset(g_conns, 0, sizeof(g_conns));
    (void)chunk_sz;

    size_t pos = 0;
    while (pos + 8 <= sz) {
        if (buf[pos] != 'T' || buf[pos + 1] != 'L') { free(buf); return 1; }
        uint8_t flags = buf[pos + 2];
        uint16_t cid = read_u16_be(buf + pos + 4);
        uint16_t clen = read_u16_be(buf + pos + 6);
        pos += 8;
        if (pos + clen > sz) { free(buf); return 1; }
        process_chunk_naive(cid, buf + pos, clen, flags);
        pos += clen;
    }
    free(buf);
    return 0;
}

static int run_bench(void) {
    const size_t target = 32 * 1024 * 1024;
    const uint16_t payload_sz = 16384;
    uint8_t *rec = (uint8_t *)malloc(5 + payload_sz);
    rec[0] = 23; rec[1] = 0x03; rec[2] = 0x03;
    rec[3] = (uint8_t)(payload_sz >> 8); rec[4] = (uint8_t)(payload_sz & 0xFF);
    for (size_t i = 0; i < payload_sz; i++) rec[5 + i] = (uint8_t)(i * 13 + 7);
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    size_t done = 0;
    uint64_t ev = 0;
    volatile uint64_t sink = 0;
    while (done < target) {
        /* Intentional slow work per byte in starter */
        uint64_t h = 0xcbf29ce484222325ULL;
        for (int r = 0; r < 6; r++) h ^= fnv1a_bytes(rec + 5, payload_sz);
        sink ^= h;
        done += 5 + payload_sz;
        ev++;
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    free(rec);
    (void)sink;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = (double)done / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"bytes\":%zu,\"events\":%llu,\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           done, (unsigned long long)ev, sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        size_t cs = 0;
        for (int i = 3; i < argc; i++) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) cs = (size_t)atoi(argv[++i]);
            else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) i += 2;
        }
        return parse_file(argv[2], cs);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: tlsrec <parse file | bench>\n");
    return 2;
}
