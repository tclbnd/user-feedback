#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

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

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int read_uleb_naive(const uint8_t *buf, size_t len, size_t *pos, uint32_t *out) {
    uint32_t val = 0, shift = 0;
    while (*pos < len) {
        uint8_t b = buf[(*pos)++];
        val |= (uint32_t)(b & 0x7FU) << shift;
        if ((b & 0x80U) == 0) { *out = val; return 0; }
        shift += 7;
        if (shift > 35) return -1;
    }
    return -1;
}

static int verify_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) { printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(f, 0, SEEK_END);
    long sz_l = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz_l < 8) { fclose(f); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    size_t sz = (size_t)sz_l;
    uint8_t *buf = (uint8_t *)malloc(sz);
    if (!buf || fread(buf, 1, sz, f) != sz) { free(buf); fclose(f); return 1; }
    fclose(f);

    if (memcmp(buf, "\0asm", 4) != 0) { free(buf); printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    if (read_u32_le(buf + 4) != 1U) { free(buf); printf("{\"ok\":false,\"error\":\"BAD_VERSION\"}\n"); return 1; }

    size_t pos = 8;
    uint32_t n_types = 0, n_funcs = 0, n_exports = 0;
    uint64_t zbytes = 0;
    uint64_t digest = fnv1a(0xcbf29ce484222325ULL, buf, 8);

    while (pos < sz) {
        uint8_t sid = buf[pos++];
        uint32_t slen = 0;
        if (read_uleb_naive(buf, sz, &pos, &slen) != 0 || pos + slen > sz) {
            free(buf); printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1;
        }
        const uint8_t *sec = buf + pos;
        size_t sp = 0;
        if (sid == 1) {
            read_uleb_naive(sec, slen, &sp, &n_types);
            digest = fnv1a(digest, &sid, 1);
            digest = fnv1a(digest, sec, slen);
        } else if (sid == 3) {
            read_uleb_naive(sec, slen, &sp, &n_funcs);
            digest = fnv1a(digest, &sid, 1);
            digest = fnv1a(digest, sec, slen);
        } else if (sid == 7) {
            read_uleb_naive(sec, slen, &sp, &n_exports);
            digest = fnv1a(digest, &sid, 1);
            digest = fnv1a(digest, sec, slen);
        } else if (sid == 0) {
            uint32_t nlen = 0;
            read_uleb_naive(sec, slen, &sp, &nlen);
            if (nlen == 5 && sp + 5 + 12 <= slen && memcmp(sec + sp, "zdata", 5) == 0) {
                sp += 5;
                uint32_t raw_len = read_u32_le(sec + sp);
                uint32_t comp_len = read_u32_le(sec + sp + 4);
                uint32_t crc_exp = read_u32_le(sec + sp + 8);
                sp += 12;
                uint8_t *raw = (uint8_t *)malloc(raw_len ? raw_len : 1);
                size_t ip = 0, op = 0;
                const uint8_t *in = sec + sp;
                while (ip < comp_len && op < raw_len) {
                    uint8_t tag = in[ip++];
                    if (tag < 0x80) {
                        size_t lit = (size_t)tag + 1;
                        memcpy(raw + op, in + ip, lit);
                        ip += lit; op += lit;
                    } else {
                        size_t ml = (size_t)(tag & 0x7F) + 3;
                        size_t dist = ((size_t)in[ip] << 8) | in[ip + 1];
                        ip += 2;
                        for (size_t k = 0; k < ml; k++) { raw[op] = raw[op - dist]; op++; }
                    }
                }
                if (crc32_slow(raw, raw_len) != crc_exp) {
                    free(raw); free(buf); printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n"); return 1;
                }
                digest = fnv1a(digest, &sid, 1);
                digest = fnv1a(digest, raw, raw_len);
                zbytes += raw_len;
                free(raw);
            } else {
                digest = fnv1a(digest, &sid, 1);
                digest = fnv1a(digest, sec, slen);
            }
        } else {
            digest = fnv1a(digest, &sid, 1);
            digest = fnv1a(digest, sec, slen);
        }
        pos += slen;
    }

    free(buf);
    printf("{\"ok\":true,\"types\":%u,\"funcs\":%u,\"exports\":%u,\"zdata_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           n_types, n_funcs, n_exports, (unsigned long long)zbytes, (unsigned long long)digest);
    return 0;
}

static void write_uleb(FILE *f, uint32_t v) {
    do {
        uint8_t b = (uint8_t)(v & 0x7FU);
        v >>= 7;
        if (v) b |= 0x80U;
        fputc(b, f);
    } while (v);
}

static int run_bench(void) {
    const char *tmp = ".bench_tmp.wasm";
    FILE *f = fopen(tmp, "wb");
    if (!f) return 1;
    fwrite("\0asm\x01\x00\x00\x00", 1, 8, f);
    const uint32_t n_sec = 128;
    const uint32_t chunk = 262144;
    uint8_t *raw = (uint8_t *)malloc(chunk);
    uint8_t *comp = (uint8_t *)malloc(chunk + 4096);
    for (uint32_t i = 0; i < n_sec; i++) {
        uint8_t pat[64];
        for (int k = 0; k < 64; k++) pat[k] = (uint8_t)((i * 11 + k * 5) & 0xFF);
        for (uint32_t j = 0; j < chunk; j++) raw[j] = pat[j & 63U];
        uint32_t clen = 0;
        comp[clen++] = 63; memcpy(comp + clen, pat, 64); clen += 64;
        uint32_t rem = chunk - 64;
        while (rem > 0) {
            uint32_t ml = rem > 130 ? 130 : rem;
            if (ml < 3) { comp[clen++] = (uint8_t)(ml - 1); memcpy(comp + clen, raw + (chunk - rem), ml); clen += ml; }
            else { comp[clen++] = (uint8_t)(0x80U | (ml - 3U)); comp[clen++] = 0; comp[clen++] = 64; }
            rem -= ml;
        }
        uint32_t crc = crc32_slow(raw, chunk);
        fputc(0, f);
        write_uleb(f, 1U + 5U + 12U + clen);
        fputc(5, f); fwrite("zdata", 1, 5, f);
        uint8_t hdr[12] = {
            (uint8_t)(chunk), (uint8_t)(chunk >> 8), (uint8_t)(chunk >> 16), (uint8_t)(chunk >> 24),
            (uint8_t)(clen), (uint8_t)(clen >> 8), (uint8_t)(clen >> 16), (uint8_t)(clen >> 24),
            (uint8_t)(crc), (uint8_t)(crc >> 8), (uint8_t)(crc >> 16), (uint8_t)(crc >> 24),
        };
        fwrite(hdr, 1, 12, f);
        fwrite(comp, 1, clen, f);
    }
    fclose(f); free(raw); free(comp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int rc = verify_file(tmp);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);
    if (rc != 0) return rc;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = ((double)n_sec * (double)chunk) / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"types\":0,\"funcs\":0,\"exports\":0,\"zdata_bytes\":%llu,\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           (unsigned long long)((uint64_t)n_sec * chunk), sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "verify") == 0) return verify_file(argv[2]);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: wasmchk <verify file | bench>\n");
    return 2;
}
