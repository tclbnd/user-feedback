#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF); p[3] = (uint8_t)((v >> 24) & 0xFF);
}
static void wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
}

static uint32_t crc32_slow(const uint8_t *buf, size_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) {
        crc ^= buf[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
        }
    }
    return crc ^ 0xFFFFFFFFu;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *buf, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)buf[i];
        h *= 0x100000001B3ULL;
    }
    return h;
}

static int lz77_decode_naive(const uint8_t *in, size_t in_len, uint8_t *out, size_t raw_len, size_t *out_written) {
    size_t ip = 0, op = 0;
    while (ip < in_len) {
        uint8_t tok = in[ip++];
        if ((tok & 0x80u) == 0) {
            size_t lit = (size_t)(tok & 0x7Fu) + 1;
            memcpy(out + op, in + ip, lit);
            ip += lit;
            op += lit;
        } else {
            size_t len = (size_t)(tok & 0x7Fu) + 3;
            uint16_t dist = (uint16_t)(((uint16_t)in[ip] << 8) | (uint16_t)in[ip + 1]);
            ip += 2;
            for (size_t k = 0; k < len; k++) {
                out[op] = out[op - dist];
                op++;
            }
        }
    }
    *out_written = op;
    return op == raw_len ? 0 : -1;
}

static int verify_file(const char *path, int quiet, uint64_t *out_raw_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (!quiet) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 16) {
        fclose(fp);
        if (!quiet) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
        return 1;
    }
    uint8_t *data = (uint8_t *)malloc((size_t)fsz);
    if (!data || fread(data, 1, (size_t)fsz, fp) != (size_t)fsz) {
        free(data); fclose(fp);
        if (!quiet) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fclose(fp);
    if (memcmp(data, "EBPF01\0\0", 8) != 0) {
        free(data);
        if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_HEADER\"}\n");
        return 1;
    }
    uint32_t sec_cnt = rd_u32(data + 8);
    if (sec_cnt == 0 || sec_cnt > 1024) {
        free(data);
        if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_HEADER\"}\n");
        return 1;
    }
    size_t pos = 16;
    uint32_t progs = 0, maps = 0;
    uint64_t total_insns = 0, total_raw = 0;
    uint64_t digest = 0xCBF29CE484222325ULL;
    for (uint32_t i = 0; i < sec_cnt; i++) {
        if (pos + 22 > (size_t)fsz) {
            free(data);
            if (!quiet) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
            return 1;
        }
        uint8_t stype = data[pos];
        uint8_t codec = data[pos + 1];
        uint16_t nlen = rd_u16(data + pos + 4);
        uint32_t raw_len = rd_u32(data + pos + 6);
        uint32_t comp_len = rd_u32(data + pos + 10);
        uint32_t want_crc = rd_u32(data + pos + 14);
        pos += 22;
        if (pos + nlen + comp_len > (size_t)fsz) {
            free(data);
            if (!quiet) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
            return 1;
        }
        pos += nlen;
        const uint8_t *comp = data + pos;
        pos += comp_len;
        uint8_t *raw_buf = NULL;
        const uint8_t *raw_ptr = comp;
        if (codec == 1) {
            raw_buf = (uint8_t *)malloc(raw_len + 256);
            size_t got = 0;
            if (!raw_buf || lz77_decode_naive(comp, comp_len, raw_buf, raw_len, &got) != 0) {
                free(raw_buf); free(data);
                if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_BITSTREAM\"}\n");
                return 1;
            }
            raw_ptr = raw_buf;
        }
        if (crc32_slow(raw_ptr, raw_len) != want_crc) {
            free(raw_buf); free(data);
            if (!quiet) printf("{\"ok\":false,\"error\":\"CRC_MISMATCH\"}\n");
            return 1;
        }
        if (stype == 1) {
            if (raw_len == 0 || (raw_len % 8) != 0) {
                free(raw_buf); free(data);
                if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_INSN\"}\n");
                return 1;
            }
            progs++;
            total_insns += raw_len / 8;
        } else if (stype == 2) {
            maps++;
        }
        digest = fnv1a_update(digest, raw_ptr, raw_len);
        total_raw += raw_len;
        free(raw_buf);
    }
    free(data);
    if (out_raw_bytes) *out_raw_bytes = total_raw;
    if (!quiet) {
        printf("{\"ok\":true,\"sections\":%u,\"progs\":%u,\"maps\":%u,\"insns\":%llu,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               sec_cnt, progs, maps, (unsigned long long)total_insns, (unsigned long long)total_raw, (unsigned long long)digest);
    }
    return 0;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static size_t lz77_encode_array_chunk(const uint8_t *raw, size_t n, uint8_t *out) {
    size_t ip = 0, op = 0;
    while (ip < n) {
        if (ip >= 504 && n - ip >= 3) {
            size_t max_m = n - ip;
            if (max_m > 130) max_m = 130;
            size_t m = 0;
            while (m < max_m && raw[ip + m] == raw[ip - 504 + m]) m++;
            if (m >= 3) {
                out[op++] = (uint8_t)(0x80u | (uint8_t)(m - 3));
                out[op++] = (uint8_t)(504 >> 8);
                out[op++] = (uint8_t)(504 & 0xFF);
                ip += m;
                continue;
            }
        }
        size_t lit = 1;
        while (lit < 128 && ip + lit < n) {
            if (ip + lit >= 504 && n - (ip + lit) >= 3 &&
                raw[ip + lit] == raw[ip + lit - 504] &&
                raw[ip + lit + 1] == raw[ip + lit + 1 - 504] &&
                raw[ip + lit + 2] == raw[ip + lit + 2 - 504]) {
                break;
            }
            lit++;
        }
        out[op++] = (uint8_t)(lit - 1);
        memcpy(out + op, raw + ip, lit);
        op += lit;
        ip += lit;
    }
    return op;
}

static int run_bench(void) {
    const char *path = ".bench_tmp.ebpf";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    const uint32_t pairs = 9;
    const uint32_t sec_cnt = 1 + pairs * 2;
    uint8_t hdr[16] = {'E','B','P','F','0','1',0,0};
    wr_u32(hdr + 8, sec_cnt);
    wr_u32(hdr + 12, 0);
    fwrite(hdr, 1, 16, fp);

    /* 1 valid PROG section: MOV64_IMM R0, 0; EXIT */
    uint8_t prog[16] = {0xB7, 0x00, 0, 0, 0, 0, 0, 0, 0x95, 0x00, 0, 0, 0, 0, 0, 0};
    uint8_t sh[22];
    memset(sh, 0, sizeof(sh));
    sh[0] = 1; sh[1] = 0; wr_u16(sh + 4, 4); wr_u32(sh + 6, 16); wr_u32(sh + 10, 16);
    wr_u32(sh + 14, crc32_slow(prog, 16)); wr_u32(sh + 18, 0);
    fwrite(sh, 1, 22, fp);
    fwrite("main", 1, 4, fp);
    fwrite(prog, 1, 16, fp);

    const uint32_t entries = 8000;
    const uint32_t rec_sz = 504;
    const uint32_t raw_len = 4 + entries * rec_sz;
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    uint8_t *comp = (uint8_t *)malloc(raw_len + 65536);
    if (!raw || !comp) { free(raw); free(comp); fclose(fp); return 1; }
    wr_u32(raw, entries);
    for (uint32_t e = 0; e < entries; e++) {
        uint8_t *p = raw + 4 + (size_t)e * rec_sz;
        wr_u32(p, e);
        memset(p + 4, (int)('A' + (e & 15)), 500);
    }
    uint32_t raw_crc = crc32_slow(raw, raw_len);
    size_t comp_len = lz77_encode_array_chunk(raw, raw_len, comp);

    for (uint32_t i = 0; i < pairs; i++) {
        uint32_t mid = i + 1;
        uint8_t mdef[16];
        wr_u32(mdef + 0, 2); wr_u32(mdef + 4, 4); wr_u32(mdef + 8, 500); wr_u32(mdef + 12, entries);
        char mname[16];
        int mn = snprintf(mname, sizeof(mname), "map_%u", mid);
        memset(sh, 0, sizeof(sh));
        sh[0] = 2; sh[1] = 0; wr_u16(sh + 4, (uint16_t)mn); wr_u32(sh + 6, 16); wr_u32(sh + 10, 16);
        wr_u32(sh + 14, crc32_slow(mdef, 16)); wr_u32(sh + 18, mid);
        fwrite(sh, 1, 22, fp);
        fwrite(mname, 1, (size_t)mn, fp);
        fwrite(mdef, 1, 16, fp);

        int use_lz = (i >= 5);
        char dname[16];
        int dn = snprintf(dname, sizeof(dname), "zdat_%u", mid);
        memset(sh, 0, sizeof(sh));
        sh[0] = 3; sh[1] = (uint8_t)(use_lz ? 1 : 0); wr_u16(sh + 4, (uint16_t)dn);
        wr_u32(sh + 6, raw_len); wr_u32(sh + 10, (uint32_t)(use_lz ? comp_len : raw_len));
        wr_u32(sh + 14, raw_crc); wr_u32(sh + 18, mid);
        fwrite(sh, 1, 22, fp);
        fwrite(dname, 1, (size_t)dn, fp);
        fwrite(use_lz ? comp : raw, 1, use_lz ? comp_len : raw_len, fp);
    }
    free(raw);
    free(comp);
    fclose(fp);

    double t0 = now_sec();
    uint64_t got_raw = 0;
    int rc = verify_file(path, 1, &got_raw);
    double dt = now_sec() - t0;
    remove(path);
    if (rc != 0) {
        printf("{\"ok\":false,\"error\":\"BENCH_FAIL\"}\n");
        return 1;
    }
    double mib_s = ((double)got_raw / (1024.0 * 1024.0)) / (dt > 1e-9 ? dt : 1e-9);
    printf("{\"ok\":true,\"raw_bytes\":%llu,\"elapsed_s\":%.4f,\"mib_per_s\":%.2f}\n",
           (unsigned long long)got_raw, dt, mib_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (argc == 3 && strcmp(argv[1], "verify") == 0) {
        return verify_file(argv[2], 0, NULL);
    }
    fprintf(stderr, "usage: %s verify <file> | bench\n", argv[0]);
    return 2;
}
