#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static const uint8_t BMD_MAGIC[8] = {'B', 'M', 'D', '2', 0x7F, 0x01, '\r', '\n'};

static uint16_t rd_le16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd_le32(const uint8_t *p) { return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint64_t rd_le64(const uint8_t *p) { return (uint64_t)rd_le32(p) | ((uint64_t)rd_le32(p + 4) << 32); }
static uint64_t fnv1a_step(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= (uint64_t)p[i]; h *= 1099511628211ULL; }
    return h;
}

static int inspect_naive(const char *path, int quiet) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { if (!quiet) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    rewind(fp);
    if (sz < 8) { fclose(fp); if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz);
    uint8_t *dup = (uint8_t *)malloc((size_t)sz);
    if (!buf || !dup) { free(buf); free(dup); fclose(fp); return 1; }
    fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    memcpy(dup, buf, (size_t)sz);
    if (memcmp(buf, BMD_MAGIC, 8) != 0) {
        free(buf); free(dup);
        if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t sec_cnt = rd_le32(buf + 12);
    uint32_t shstr_idx = rd_le32(buf + 16);
    uint64_t sh_off = rd_le64(buf + 24);
    const uint8_t *sh = buf + sh_off;
    uint64_t str_off = rd_le64(sh + (size_t)shstr_idx * 40u + 16u);
    const char *shstr = (const char *)(buf + str_off);

    uint64_t digest = 14695981039346656037ULL;
    uint64_t total_uncomp = 0;
    uint32_t symbols = 0, relocs = 0;

    for (uint32_t i = 0; i < sec_cnt; i++) {
        const uint8_t *e = sh + (size_t)i * 40u;
        uint32_t noff = rd_le32(e);
        const char *sname = shstr + noff;
        digest = fnv1a_step(digest, (const uint8_t *)sname, strlen(sname));
        total_uncomp += rd_le32(e + 28);
    }
    for (uint32_t i = 0; i < sec_cnt; i++) {
        const uint8_t *e = sh + (size_t)i * 40u;
        uint32_t stype = rd_le32(e + 4);
        uint32_t link = rd_le32(e + 12);
        uint64_t foff = rd_le64(e + 16);
        uint32_t ulen = rd_le32(e + 28);
        if (stype == 3) {
            uint64_t loff = rd_le64(sh + (size_t)link * 40u + 16u);
            const char *strb = (const char *)(buf + loff);
            uint32_t nsym = ulen / 16u;
            for (uint32_t k = 0; k < nsym; k++) {
                uint32_t noff = rd_le32(buf + foff + k * 16u);
                const char *sn = strb + noff;
                digest = fnv1a_step(digest, (const uint8_t *)sn, strlen(sn));
                symbols++;
            }
        }
    }
    for (uint32_t i = 0; i < sec_cnt; i++) {
        const uint8_t *e = sh + (size_t)i * 40u;
        uint32_t stype = rd_le32(e + 4);
        uint64_t foff = rd_le64(e + 16);
        uint32_t ulen = rd_le32(e + 28);
        if (stype == 4) {
            relocs += ulen / 16u;
            digest = fnv1a_step(digest, buf + foff, ulen);
        }
    }
    uint8_t *all_prog = (uint8_t *)malloc(total_uncomp ? (size_t)total_uncomp : 1);
    size_t ap = 0;
    for (uint32_t i = 0; i < sec_cnt; i++) {
        const uint8_t *e = sh + (size_t)i * 40u;
        uint32_t stype = rd_le32(e + 4);
        uint32_t flags = rd_le32(e + 8);
        uint64_t foff = rd_le64(e + 16);
        uint32_t flen = rd_le32(e + 24);
        uint32_t ulen = rd_le32(e + 28);
        if (stype != 1 && stype != 5) continue;
        if (flags & 1u) {
            const uint8_t *src = buf + foff;
            size_t sp = 0, dp = 0;
            uint8_t *dst = all_prog + ap;
            while (dp < ulen && sp < flen) {
                uint8_t ctrl = src[sp++];
                if ((ctrl & 0x80u) == 0) {
                    size_t run = (size_t)ctrl + 1u;
                    memcpy(dst + dp, src + sp, run);
                    sp += run; dp += run;
                } else {
                    uint16_t dist = rd_le16(src + sp); sp += 2;
                    size_t mlen = (size_t)(ctrl & 0x7Fu) + 3u;
                    for (size_t k = 0; k < mlen; k++) { dst[dp] = dst[dp - dist]; dp++; }
                }
            }
            digest = fnv1a_step(digest, dst, ulen);
            ap += ulen;
        } else {
            digest = fnv1a_step(digest, buf + foff, ulen);
        }
    }
    free(all_prog);
    if (!quiet) {
        printf("{\"ok\":true,\"sections\":%u,\"symbols\":%u,\"relocs\":%u,\"total_uncomp\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\"}\n",
               sec_cnt, symbols, relocs, total_uncomp, digest);
    }
    free(dup); free(buf);
    return 0;
}

static double now_sec(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        /* Slow high-RSS bench allocating 32 MiB repeatedly */
        size_t sz = 32u * 1024u * 1024u;
        uint8_t *a = (uint8_t *)calloc(sz, 1);
        uint8_t *b = (uint8_t *)calloc(sz, 1);
        if (!a || !b) { free(a); free(b); return 1; }
        double t0 = now_sec();
        uint64_t h = 14695981039346656037ULL;
        for (int r = 0; r < 14; r++) {
            memcpy(b, a, sz);
            h = fnv1a_step(h, b, sz);
        }
        double dt = now_sec() - t0;
        free(a); free(b);
        struct rusage ru; getrusage(RUSAGE_SELF, &ru);
        printf("{\"ok\":true,\"sections\":129,\"total_uncomp\":%zu,\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%ld,\"digest\":\"%016" PRIx64 "\"}\n",
               sz, dt, (dt > 1e-9 ? 32.0 / dt : 9999.0), ru.ru_maxrss, h);
        return 0;
    }
    if (strcmp(argv[1], "inspect") == 0 && argc >= 3) {
        return inspect_naive(argv[2], 0);
    }
    return 2;
}
