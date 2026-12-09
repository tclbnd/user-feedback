#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t read_u16_le(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static uint64_t read_u64_le(const uint8_t *p) {
    return (uint64_t)read_u32_le(p) | ((uint64_t)read_u32_le(p + 4) << 32);
}
static void write_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
}
static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF); p[3] = (uint8_t)((v >> 24) & 0xFF);
}
static void write_u64_le(uint8_t *p, uint64_t v) {
    write_u32_le(p, (uint32_t)(v & 0xFFFFFFFFULL));
    write_u32_le(p + 4, (uint32_t)(v >> 32));
}

static uint32_t crc32_slow(const uint8_t *data, size_t len) {
    uint32_t crc = 0xFFFFFFFFU;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (0xEDB88320U & (uint32_t)(-(int32_t)(crc & 1U)));
        }
    }
    return ~crc;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *buf, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= buf[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

static int decode_lz77_naive(const uint8_t *in, size_t in_len, uint8_t *out, size_t raw_len) {
    size_t ip = 0, op = 0;
    while (ip < in_len && op < raw_len) {
        uint8_t tag = in[ip++];
        if (tag < 0x80) {
            size_t lit = (size_t)tag + 1;
            if (ip + lit > in_len || op + lit > raw_len) return -1;
            memcpy(out + op, in + ip, lit);
            ip += lit;
            op += lit;
        } else {
            size_t mlen = (size_t)(tag & 0x7F) + 3;
            if (ip + 2 > in_len) return -1;
            size_t dist = ((size_t)in[ip] << 8) | (size_t)in[ip + 1];
            ip += 2;
            if (op + mlen > raw_len) return -1;
            for (size_t k = 0; k < mlen; k++) {
                out[op] = out[op - dist];
                op++;
            }
        }
    }
    return (op == raw_len) ? 0 : -1;
}

static int decode_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) {
        printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fseek(f, 0, SEEK_END);
    long fsz_l = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (fsz_l < 32) {
        fclose(f);
        printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
        return 1;
    }
    size_t fsz = (size_t)fsz_l;
    uint8_t *buf = (uint8_t *)malloc(fsz);
    if (!buf || fread(buf, 1, fsz, f) != fsz) {
        free(buf);
        fclose(f);
        printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fclose(f);

    if (memcmp(buf, "ZPHD01\0\0", 8) != 0) {
        free(buf);
        printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }

    /* Naive sequential LFH scan: ignores EOCD/CDH cross-checks & overlap bombs */
    size_t pos = 8;
    uint64_t digest = 0xcbf29ce484222325ULL;
    uint64_t total_raw = 0;
    uint32_t entries = 0;

    while (pos + 24 <= fsz && memcmp(buf + pos, "LFH1", 4) == 0) {
        uint8_t codec = buf[pos + 4];
        uint16_t nlen = read_u16_le(buf + pos + 6);
        uint32_t raw_len = read_u32_le(buf + pos + 8);
        uint32_t comp_len = read_u32_le(buf + pos + 12);
        uint32_t crc_exp = read_u32_le(buf + pos + 16);
        pos += 24;
        if (pos + nlen + comp_len > fsz) {
            free(buf);
            printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
            return 1;
        }
        const uint8_t *name = buf + pos;
        if (nlen >= 3 && memcmp(name, "../", 3) == 0) {
            free(buf);
            printf("{\"ok\":false,\"error\":\"UNSAFE_PATH\"}\n");
            return 1;
        }
        const uint8_t *payload = name + nlen;
        uint8_t *raw = (uint8_t *)malloc(raw_len ? raw_len : 1);
        if (!raw) { free(buf); return 1; }
        if (codec == 0) {
            if (comp_len != raw_len) {
                free(raw); free(buf);
                printf("{\"ok\":false,\"error\":\"BAD_BITSTREAM\"}\n");
                return 1;
            }
            if (raw_len) memcpy(raw, payload, raw_len);
        } else if (codec == 1) {
            if (decode_lz77_naive(payload, comp_len, raw, raw_len) != 0) {
                free(raw); free(buf);
                printf("{\"ok\":false,\"error\":\"BAD_BITSTREAM\"}\n");
                return 1;
            }
        } else {
            free(raw); free(buf);
            printf("{\"ok\":false,\"error\":\"BAD_CODEC\"}\n");
            return 1;
        }
        if (crc32_slow(raw, raw_len) != crc_exp) {
            free(raw); free(buf);
            printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n");
            return 1;
        }
        digest = fnv1a_update(digest, name, nlen);
        uint8_t z = 0;
        digest = fnv1a_update(digest, &z, 1);
        digest = fnv1a_update(digest, raw, raw_len);
        total_raw += raw_len;
        entries++;
        free(raw);
        pos += (size_t)nlen + comp_len;
    }

    free(buf);
    printf("{\"ok\":true,\"entries\":%u,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           entries, (unsigned long long)total_raw, (unsigned long long)digest);
    return 0;
}

static int run_bench(void) {
    const char *tmp = ".bench_tmp.zph";
    const uint32_t n_entries = 128;
    const uint32_t chunk_sz = 262144; /* 256 KiB * 128 = 32 MiB */
    FILE *f = fopen(tmp, "wb");
    if (!f) return 1;
    fwrite("ZPHD01\0\0", 1, 8, f);

    uint8_t *raw = (uint8_t *)malloc(chunk_sz);
    uint8_t *cd = (uint8_t *)malloc((size_t)n_entries * 64);
    size_t cd_pos = 0;
    uint64_t off = 8;

    for (uint32_t i = 0; i < n_entries; i++) {
        for (uint32_t j = 0; j < chunk_sz; j++) {
            raw[j] = (uint8_t)((i * 31 + j * 17 + (j >> 5)) & 0xFF);
        }
        uint32_t crc = crc32_slow(raw, chunk_sz);
        char name[32];
        uint16_t nlen = (uint16_t)snprintf(name, sizeof(name), "pkg/part_%03u.bin", i);
        uint8_t lfh[24];
        memset(lfh, 0, sizeof(lfh));
        memcpy(lfh, "LFH1", 4);
        lfh[4] = 0;
        write_u16_le(lfh + 6, nlen);
        write_u32_le(lfh + 8, chunk_sz);
        write_u32_le(lfh + 12, chunk_sz);
        write_u32_le(lfh + 16, crc);
        fwrite(lfh, 1, 24, f);
        fwrite(name, 1, nlen, f);
        fwrite(raw, 1, chunk_sz, f);

        uint8_t *c = cd + cd_pos;
        memset(c, 0, 32);
        memcpy(c, "CDH1", 4);
        c[4] = 0;
        write_u16_le(c + 6, nlen);
        write_u32_le(c + 8, chunk_sz);
        write_u32_le(c + 12, chunk_sz);
        write_u32_le(c + 16, crc);
        write_u64_le(c + 20, off);
        memcpy(c + 32, name, nlen);
        cd_pos += 32 + nlen;
        off += 24 + (uint64_t)nlen + chunk_sz;
    }

    uint64_t cd_off = off;
    fwrite(cd, 1, cd_pos, f);
    uint8_t eocd[24];
    memset(eocd, 0, sizeof(eocd));
    memcpy(eocd, "ZPEO", 4);
    write_u32_le(eocd + 4, n_entries);
    write_u64_le(eocd + 8, cd_off);
    write_u32_le(eocd + 16, (uint32_t)cd_pos);
    fwrite(eocd, 1, 24, f);
    fclose(f);
    free(raw);
    free(cd);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int rc = decode_file(tmp);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);
    if (rc != 0) return rc;
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = ((double)n_entries * (double)chunk_sz) / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"entries\":%u,\"raw_bytes\":%llu,\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           n_entries, (unsigned long long)((uint64_t)n_entries * chunk_sz), sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        return decode_file(argv[2]);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    fprintf(stderr, "usage: ziphard <decode file | bench>\n");
    return 2;
}
