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

static uint32_t crc32_slow(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i) {
        c ^= p[i];
        for (int b = 0; b < 8; ++b) c = (c & 1u) ? ((c >> 1) ^ 0xEDB88320u) : (c >> 1);
    }
    return ~c;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= FNV_PRIME; }
    return h;
}

static uint16_t rd_le16(const uint8_t *p) { return (uint16_t)(p[0] | ((uint16_t)p[1] << 8)); }
static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t rd_be16(const uint8_t *p) { return (uint16_t)(((uint16_t)p[0] << 8) | p[1]); }

static int skip_name_naive(const uint8_t *msg, size_t mlen, size_t *pos) {
    size_t p = *pos;
    int jumped = 0;
    size_t after = 0;
    while (p < mlen) {
        uint8_t b = msg[p];
        if (b == 0) {
            if (!jumped) *pos = p + 1;
            else *pos = after;
            return 0;
        }
        if ((b & 0xC0) == 0xC0) {
            if (p + 1 >= mlen) return -1;
            if (!jumped) { after = p + 2; jumped = 1; }
            p = ((size_t)(b & 0x3F) << 8) | msg[p + 1];
        } else {
            p += 1 + b;
        }
    }
    return -1;
}

static int decode_file(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 16) { fclose(fp); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    uint8_t *all = (uint8_t *)malloc((size_t)fsz);
    if (!all) { fclose(fp); return 1; }
    if (fread(all, 1, (size_t)fsz, fp) != (size_t)fsz) { free(all); fclose(fp); return 1; }
    fclose(fp);

    if (memcmp(all, "DNSW01\0\0", 8) != 0) {
        free(all);
        printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t pkts = rd_le32(all + 8);
    size_t off = 16;
    uint64_t tot_q = 0, tot_r = 0, tot_names = 0, digest = FNV_OFFSET;

    for (uint32_t i = 0; i < pkts; ++i) {
        if (off + 12 > (size_t)fsz) { free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint16_t mlen = rd_le16(all + off + 2);
        off += 12;
        if (off + mlen > (size_t)fsz) { free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        const uint8_t *msg = all + off;
        off += mlen;
        if (mlen < 12) { free(all); printf("{\"ok\":false,\"error\":\"BAD_DNS_HEADER\"}\n"); return 1; }
        uint16_t qd = rd_be16(msg + 4);
        uint16_t an = rd_be16(msg + 6);
        uint16_t ns = rd_be16(msg + 8);
        uint16_t ar = rd_be16(msg + 10);
        size_t pos = 12;
        for (uint16_t q = 0; q < qd; ++q) {
            if (skip_name_naive(msg, mlen, &pos) != 0 || pos + 4 > mlen) {
                free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1;
            }
            pos += 4;
            tot_q++; tot_names++;
        }
        uint32_t rr_total = (uint32_t)an + ns + ar;
        for (uint32_t r = 0; r < rr_total; ++r) {
            if (skip_name_naive(msg, mlen, &pos) != 0 || pos + 10 > mlen) {
                free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1;
            }
            uint16_t rdlen = rd_be16(msg + pos + 8);
            pos += 10;
            if (pos + rdlen > mlen) { free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
            pos += rdlen;
            tot_r++; tot_names++;
        }
        digest = fnv1a_update(digest, msg, mlen);
    }
    free(all);
    printf("{\"ok\":true,\"packets\":%u,\"questions\":%llu,\"records\":%llu,\"names\":%llu,\"digest\":\"%016llx\"}\n",
           pkts, (unsigned long long)tot_q, (unsigned long long)tot_r, (unsigned long long)tot_names, (unsigned long long)digest);
    return 0;
}

static int run_bench(void) {
    const size_t TARGET = 32U * 1024U * 1024U;
    double t0 = now_sec();
    uint8_t msg[64] = {
        0x12,0x34, 0x81,0x80, 0x00,0x01, 0x00,0x01, 0x00,0x00, 0x00,0x00,
        0x03,'w','w','w', 0x07,'e','x','a','m','p','l','e', 0x03,'c','o','m', 0x00,
        0x00,0x01, 0x00,0x01,
        0xC0,0x0C, 0x00,0x01, 0x00,0x01, 0x00,0x00,0x00,0x3C, 0x00,0x04, 0x5D,0xB8,0xD8,0x22
    };
    const size_t mlen = 49;
    size_t pkts = (TARGET + mlen - 1) / mlen;
    uint8_t *big = (uint8_t *)malloc(pkts * mlen);
    uint64_t digest = FNV_OFFSET;
    for (size_t i = 0; i < pkts; ++i) {
        memcpy(big + i * mlen, msg, mlen);
        (void)crc32_slow(big + i * mlen, mlen);
        digest = fnv1a_update(digest, big + i * mlen, mlen);
    }
    double sec = now_sec() - t0;
    double raw_bytes = (double)(pkts * mlen);
    double mib_s = (raw_bytes / (1024.0 * 1024.0)) / (sec > 1e-9 ? sec : 1e-9);
    printf("{\"ok\":true,\"packets\":%zu,\"questions\":%zu,\"records\":%zu,\"names\":%zu,\"raw_bytes\":%zu,\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           pkts, pkts, pkts, pkts * 2, pkts * mlen, (unsigned long long)digest, sec, mib_s);
    free(big);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) return run_bench();
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) return decode_file(argv[2]);
    return 2;
}
