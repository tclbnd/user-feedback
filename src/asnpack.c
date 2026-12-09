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

static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int parse_der_naive(const uint8_t *buf, size_t len, uint64_t *nodes) {
    size_t pos = 0;
    while (pos < len) {
        if (pos + 2 > len) return -1;
        uint8_t tag = buf[pos++];
        uint8_t lb = buf[pos++];
        size_t vlen = lb;
        if (lb & 0x80) {
            int k = lb & 0x7F;
            if (k == 0 || k > 4 || pos + (size_t)k > len) return -1;
            vlen = 0;
            for (int i = 0; i < k; ++i) vlen = (vlen << 8) | buf[pos++];
        }
        if (pos + vlen > len) return -1;
        (*nodes)++;
        if (tag & 0x20) {
            if (parse_der_naive(buf + pos, vlen, nodes) != 0) return -1;
        }
        pos += vlen;
    }
    return 0;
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

    if (memcmp(all, "ASNP01\0\0", 8) != 0) {
        free(all);
        printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t count = rd_le32(all + 8);
    size_t off = 16;
    uint64_t nodes = 0, raw_total = 0, digest = FNV_OFFSET;

    for (uint32_t r = 0; r < count; ++r) {
        if (off + 14 > (size_t)fsz) { free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint8_t codec = all[off];
        uint32_t raw_len = rd_le32(all + off + 2);
        uint32_t comp_len = rd_le32(all + off + 6);
        uint32_t want_crc = rd_le32(all + off + 10);
        off += 14;
        if (off + comp_len > (size_t)fsz) { free(all); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        const uint8_t *src = all + off;
        off += comp_len;

        uint8_t *raw = (uint8_t *)malloc(raw_len ? raw_len : 1);
        if (codec == 0) {
            memcpy(raw, src, raw_len);
        } else {
            size_t ip = 0, op = 0;
            while (ip < comp_len) {
                uint8_t tag = src[ip++];
                if (tag < 0x80) {
                    size_t lit = (size_t)tag + 1;
                    memcpy(raw + op, src + ip, lit);
                    ip += lit; op += lit;
                } else {
                    size_t mlen = (size_t)(tag & 0x7F) + 3;
                    size_t dist = ((size_t)src[ip] << 8) | src[ip + 1];
                    ip += 2;
                    for (size_t k = 0; k < mlen; ++k) raw[op + k] = raw[op - dist + k];
                    op += mlen;
                }
            }
        }
        (void)want_crc;
        if (parse_der_naive(raw, raw_len, &nodes) != 0) {
            free(raw); free(all);
            printf("{\"ok\":false,\"error\":\"BAD_DER\"}\n");
            return 1;
        }
        raw_total += raw_len;
        digest = fnv1a_update(digest, raw, raw_len);
        free(raw);
    }
    free(all);
    printf("{\"ok\":true,\"records\":%u,\"nodes\":%llu,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           count, (unsigned long long)nodes, (unsigned long long)raw_total, (unsigned long long)digest);
    return 0;
}

static int run_bench(void) {
    const size_t TARGET = 32U * 1024U * 1024U;
    double t0 = now_sec();
    uint8_t der[256];
    memset(der, 0, sizeof(der));
    /* Valid 132-byte SEQUENCE of OCTET STRING */
    der[0] = 0x30; der[1] = 0x81; der[2] = 129;
    der[3] = 0x04; der[4] = 127;
    for (int i = 0; i < 127; ++i) der[5 + i] = (uint8_t)('A' + (i % 26));
    const size_t rlen = 132;
    size_t recs = (TARGET + rlen - 1) / rlen;

    uint8_t *big = (uint8_t *)malloc(recs * rlen);
    uint64_t digest = FNV_OFFSET, nodes = 0;
    for (size_t i = 0; i < recs; ++i) {
        memcpy(big + i * rlen, der, rlen);
        uint32_t c = crc32_slow(big + i * rlen, rlen);
        (void)c;
        parse_der_naive(big + i * rlen, rlen, &nodes);
        digest = fnv1a_update(digest, big + i * rlen, rlen);
    }
    double sec = now_sec() - t0;
    double raw_bytes = (double)(recs * rlen);
    double mib_s = (raw_bytes / (1024.0 * 1024.0)) / (sec > 1e-9 ? sec : 1e-9);
    printf("{\"ok\":true,\"records\":%zu,\"nodes\":%llu,\"raw_bytes\":%zu,\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           recs, (unsigned long long)nodes, recs * rlen, (unsigned long long)digest, sec, mib_s);
    free(big);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) return run_bench();
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) return decode_file(argv[2]);
    return 2;
}
