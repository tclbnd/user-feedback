#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF); p[3] = (uint8_t)((v >> 24) & 0xFF);
}

static uint32_t crc32_slow(const uint8_t *d, size_t n) {
    uint32_t c = 0xFFFFFFFFU;
    for (size_t i = 0; i < n; i++) {
        c ^= d[i];
        for (int b = 0; b < 8; b++) c = (c >> 1) ^ (0xEDB88320U & (uint32_t)(-(int32_t)(c & 1U)));
    }
    return ~c;
}

static uint64_t fnv1a(uint64_t h, const uint8_t *b, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 0x100000001b3ULL; }
    return h;
}

static int skip_mp_naive(const uint8_t *b, size_t n, size_t *pos, uint64_t *vals) {
    if (*pos >= n) return -1;
    uint8_t t = b[(*pos)++];
    (*vals)++;
    if (t <= 0x7F || t >= 0xE0 || t == 0xC0 || t == 0xC2 || t == 0xC3) return 0;
    if ((t & 0xE0) == 0xA0) { size_t l = t & 0x1F; if (*pos + l > n) return -1; *pos += l; return 0; }
    if ((t & 0xF0) == 0x90) {
        size_t l = t & 0x0F;
        for (size_t i = 0; i < l; i++) if (skip_mp_naive(b, n, pos, vals) != 0) return -1;
        return 0;
    }
    if ((t & 0xF0) == 0x80) {
        size_t l = t & 0x0F;
        for (size_t i = 0; i < l; i++) {
            if (skip_mp_naive(b, n, pos, vals) != 0) return -1;
            if (skip_mp_naive(b, n, pos, vals) != 0) return -1;
        }
        return 0;
    }
    if (t == 0xCC || t == 0xD0) { if (*pos + 1 > n) return -1; *pos += 1; return 0; }
    if (t == 0xCD || t == 0xD1) { if (*pos + 2 > n) return -1; *pos += 2; return 0; }
    if (t == 0xCE || t == 0xD2 || t == 0xCA) { if (*pos + 4 > n) return -1; *pos += 4; return 0; }
    if (t == 0xCF || t == 0xD3 || t == 0xCB) { if (*pos + 8 > n) return -1; *pos += 8; return 0; }
    if (t == 0xD9 || t == 0xC4) { if (*pos + 1 > n) return -1; size_t l = b[(*pos)++]; if (*pos + l > n) return -1; *pos += l; return 0; }
    if (t == 0xDA || t == 0xC5) { if (*pos + 2 > n) return -1; size_t l = ((size_t)b[*pos] << 8) | b[*pos + 1]; *pos += 2; if (*pos + l > n) return -1; *pos += l; return 0; }
    if (t == 0xDB || t == 0xC6) { if (*pos + 4 > n) return -1; size_t l = ((size_t)b[*pos] << 24) | ((size_t)b[*pos + 1] << 16) | ((size_t)b[*pos + 2] << 8) | b[*pos + 3]; *pos += 4; if (*pos + l > n) return -1; *pos += l; return 0; }
    return -1;
}

static int decode_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(f, 0, SEEK_END); long sz_l = ftell(f); fseek(f, 0, SEEK_SET);
    if (sz_l < 16) { fclose(f); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    size_t sz = (size_t)sz_l;
    uint8_t *buf = (uint8_t *)malloc(sz);
    if (!buf || fread(buf, 1, sz, f) != sz) { free(buf); fclose(f); return 1; }
    fclose(f);
    if (memcmp(buf, "MPKA01\0\0", 8) != 0) { free(buf); printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    uint32_t rcnt = read_u32_le(buf + 8);
    size_t pos = 16;
    uint64_t values = 0, raw_total = 0, digest = 0xcbf29ce484222325ULL;
    for (uint32_t i = 0; i < rcnt; i++) {
        if (pos + 14 > sz) { free(buf); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint8_t codec = buf[pos];
        uint32_t raw_len = read_u32_le(buf + pos + 2);
        uint32_t comp_len = read_u32_le(buf + pos + 6);
        uint32_t crc_exp = read_u32_le(buf + pos + 10);
        pos += 14;
        if (pos + comp_len > sz) { free(buf); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint8_t *raw = (uint8_t *)malloc(raw_len ? raw_len : 1);
        if (codec == 0) {
            memcpy(raw, buf + pos, raw_len);
        } else {
            size_t ip = 0, op = 0; const uint8_t *in = buf + pos;
            while (ip < comp_len && op < raw_len) {
                uint8_t tag = in[ip++];
                if (tag < 0x80) { size_t l = tag + 1; memcpy(raw + op, in + ip, l); ip += l; op += l; }
                else { size_t ml = (tag & 0x7F) + 3; size_t d = ((size_t)in[ip] << 8) | in[ip + 1]; ip += 2; for (size_t k = 0; k < ml; k++) { raw[op] = raw[op - d]; op++; } }
            }
        }
        pos += comp_len;
        if (crc32_slow(raw, raw_len) != crc_exp) { free(raw); free(buf); printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n"); return 1; }
        size_t mp = 0;
        if (skip_mp_naive(raw, raw_len, &mp, &values) != 0) { free(raw); free(buf); printf("{\"ok\":false,\"error\":\"BAD_MSGPACK\"}\n"); return 1; }
        digest = fnv1a(digest, raw, raw_len);
        raw_total += raw_len;
        free(raw);
    }
    free(buf);
    printf("{\"ok\":true,\"records\":%u,\"values\":%llu,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           rcnt, (unsigned long long)values, (unsigned long long)raw_total, (unsigned long long)digest);
    return 0;
}

static int run_bench(void) {
    const char *tmp = ".bench_tmp.mpk";
    const uint32_t n_rec = 128;
    const uint32_t pay_len = 262144;
    const uint32_t raw_len = 5 + pay_len; /* bin32 (0xC6 + 4B len) + pay_len */
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    raw[0] = 0xC6;
    raw[1] = (uint8_t)(pay_len >> 24); raw[2] = (uint8_t)(pay_len >> 16);
    raw[3] = (uint8_t)(pay_len >> 8); raw[4] = (uint8_t)(pay_len);
    FILE *f = fopen(tmp, "wb");
    uint8_t fh[16] = {'M','P','K','A','0','1',0,0};
    write_u32_le(fh + 8, n_rec); write_u32_le(fh + 12, 0);
    fwrite(fh, 1, 16, f);
    for (uint32_t i = 0; i < n_rec; i++) {
        for (uint32_t j = 0; j < pay_len; j++) raw[5 + j] = (uint8_t)((i * 19 + j * 7) & 0xFF);
        uint32_t crc = crc32_slow(raw, raw_len);
        uint8_t rh[14] = {0, 0};
        write_u32_le(rh + 2, raw_len); write_u32_le(rh + 6, raw_len); write_u32_le(rh + 10, crc);
        fwrite(rh, 1, 14, f); fwrite(raw, 1, raw_len, f);
    }
    fclose(f); free(raw);
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int rc = decode_file(tmp);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);
    if (rc != 0) return rc;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = ((double)n_rec * (double)raw_len) / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"records\":%u,\"values\":%u,\"raw_bytes\":%llu,\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           n_rec, n_rec, (unsigned long long)((uint64_t)n_rec * raw_len), sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) return decode_file(argv[2]);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: msgpackx <decode file | bench>\n");
    return 2;
}
