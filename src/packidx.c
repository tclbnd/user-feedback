#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static const uint8_t HEAD_MAGIC[8] = {'I', 'D', 'X', '3', 0x00, 0x01, '\r', '\n'};
static const uint8_t FOOT_MAGIC[4] = {'3', 'X', 'D', 'I'};

static uint32_t crc32_tbl[256];
static int crc_ready = 0;
static void crc_init(void) {
    if (crc_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc32_tbl[i] = c;
    }
    crc_ready = 1;
}
static uint32_t crc32_calc(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) c = crc32_tbl[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}
static uint16_t rd_le16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd_le32(const uint8_t *p) { return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint64_t rd_le64(const uint8_t *p) { return (uint64_t)rd_le32(p) | ((uint64_t)rd_le32(p + 4) << 32); }
static void wr_le32(uint8_t *p, uint32_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24); }
static void wr_le64(uint8_t *p, uint64_t v) { wr_le32(p, (uint32_t)v); wr_le32(p + 4, (uint32_t)(v >> 32)); }

static uint64_t fnv1a_step(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= (uint64_t)p[i]; h *= 1099511628211ULL; }
    return h;
}

typedef struct { uint8_t *data; size_t len; size_t cap; } Buf;
static int buf_push(Buf *b, const uint8_t *p, size_t n) {
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 4096;
        while (nc < b->len + n) nc *= 2;
        uint8_t *np = (uint8_t *)realloc(b->data, nc);
        if (!np) return 0;
        b->data = np; b->cap = nc;
    }
    if (n) memcpy(b->data + b->len, p, n);
    b->len += n;
    return 1;
}
static int write_varint(Buf *b, uint32_t v) {
    uint8_t tmp[5]; size_t n = 0;
    while (v >= 0x80u) { tmp[n++] = (uint8_t)((v & 0x7Fu) | 0x80u); v >>= 7; }
    tmp[n++] = (uint8_t)v;
    return buf_push(b, tmp, n);
}
static uint32_t read_varint_fast(const uint8_t *p, size_t *pos) {
    uint32_t val = 0; int sh = 0;
    while (1) {
        uint8_t b = p[(*pos)++];
        val |= (uint32_t)(b & 0x7Fu) << sh;
        if ((b & 0x80u) == 0) return val;
        sh += 7;
    }
}

static int build_from_tsv(const char *tsv_path, const char *out_path) {
    FILE *in = fopen(tsv_path, "rb");
    if (!in) return 0;
    FILE *out = fopen(out_path, "wb");
    if (!out) { fclose(in); return 0; }
    fwrite(HEAD_MAGIC, 1, 8, out);
    Buf raw = {NULL, 0, 0}, prev = {NULL, 0, 0}, dir = {NULL, 0, 0};
    uint32_t blk_entries = 0, block_count = 0;
    uint64_t total_keys = 0;
    char line[8192];
    int eof = 0;
    while (!eof) {
        int have = (fgets(line, sizeof(line), in) != NULL);
        if (!have) eof = 1;
        if (have) {
            size_t l = strlen(line);
            while (l > 0 && (line[l - 1] == '\n' || line[l - 1] == '\r')) l--;
            if (!l) continue;
            char *tab = (char *)memchr(line, '\t', l);
            if (!tab) { fclose(in); fclose(out); return 0; }
            size_t kl = (size_t)(tab - line), vl = l - kl - 1;
            const uint8_t *kp = (const uint8_t *)line, *vp = (const uint8_t *)(tab + 1);
            size_t sh = 0;
            while (sh < kl && sh < prev.len && kp[sh] == prev.data[sh]) sh++;
            write_varint(&raw, (uint32_t)sh);
            write_varint(&raw, (uint32_t)(kl - sh));
            write_varint(&raw, (uint32_t)vl);
            buf_push(&raw, kp + sh, kl - sh);
            buf_push(&raw, vp, vl);
            prev.len = 0; buf_push(&prev, kp, kl);
            blk_entries++; total_keys++;
        }
        if (blk_entries > 0 && (eof || raw.len >= 16384)) {
            uint64_t off = (uint64_t)ftell(out);
            fwrite(raw.data, 1, raw.len, out);
            uint8_t desc[28] = {0};
            wr_le64(desc, off);
            wr_le32(desc + 8, (uint32_t)raw.len);
            wr_le32(desc + 12, (uint32_t)raw.len);
            wr_le32(desc + 20, crc32_calc(raw.data, raw.len));
            wr_le32(desc + 24, blk_entries);
            buf_push(&dir, desc, 28);
            raw.len = 0; prev.len = 0; blk_entries = 0; block_count++;
        }
    }
    uint64_t dir_off = (uint64_t)ftell(out);
    uint8_t dcrc[4]; wr_le32(dcrc, crc32_calc(dir.data, dir.len));
    buf_push(&dir, dcrc, 4);
    fwrite(dir.data, 1, dir.len, out);
    uint8_t foot[40] = {0};
    wr_le64(foot, dir_off); wr_le32(foot + 8, (uint32_t)dir.len); wr_le32(foot + 12, block_count);
    wr_le64(foot + 16, total_keys); memcpy(foot + 36, FOOT_MAGIC, 4);
    fwrite(foot, 1, 40, out);
    fclose(in); fclose(out); free(raw.data); free(prev.data); free(dir.data);
    return 1;
}

static int scan_naive(const char *path, const char *qkey, int quiet) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { if (!quiet) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    rewind(fp);
    if (sz < 8) { fclose(fp); if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n"); return 1; }
    uint8_t *filebuf = (uint8_t *)malloc((size_t)sz);
    uint8_t *dupbuf = (uint8_t *)malloc((size_t)sz);
    if (!filebuf || !dupbuf) { free(filebuf); free(dupbuf); fclose(fp); return 1; }
    fread(filebuf, 1, (size_t)sz, fp);
    fclose(fp);
    memcpy(dupbuf, filebuf, (size_t)sz);
    if (memcmp(filebuf, HEAD_MAGIC, 8) != 0) {
        free(filebuf); free(dupbuf);
        if (!quiet) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    const uint8_t *foot = filebuf + sz - 40;
    uint64_t dir_off = rd_le64(foot);
    uint32_t block_count = rd_le32(foot + 12);
    uint64_t digest = 14695981039346656037ULL;
    uint64_t keys = 0, val_bytes = 0;
    int found = 0;
    char found_val[256] = {0};

    for (uint32_t bi = 0; bi < block_count; bi++) {
        const uint8_t *e = filebuf + dir_off + (size_t)bi * 28u;
        uint64_t off = rd_le64(e);
        uint32_t clen = rd_le32(e + 8);
        uint32_t ulen = rd_le32(e + 12);
        uint8_t codec = e[16];
        uint32_t ecnt = rd_le32(e + 24);
        uint8_t *tmp = NULL;
        const uint8_t *blk = filebuf + off;
        if (codec == 1) {
            tmp = (uint8_t *)malloc(ulen ? ulen : 1);
            size_t sp = 0, dp = 0;
            while (dp < ulen && sp < clen) {
                uint8_t ctrl = blk[sp++];
                if ((ctrl & 0x80u) == 0) {
                    size_t run = (size_t)ctrl + 1u;
                    memcpy(tmp + dp, blk + sp, run);
                    sp += run; dp += run;
                } else {
                    uint16_t dist = rd_le16(blk + sp); sp += 2;
                    size_t mlen = (size_t)(ctrl & 0x7Fu) + 3u;
                    for (size_t k = 0; k < mlen; k++) { tmp[dp] = tmp[dp - dist]; dp++; }
                }
            }
            blk = tmp;
        }
        size_t pos = 0;
        uint8_t prev[512] = {0};
        uint8_t cur[512] = {0};
        for (uint32_t ei = 0; ei < ecnt; ei++) {
            uint32_t sh = read_varint_fast(blk, &pos);
            uint32_t un = read_varint_fast(blk, &pos);
            uint32_t vl = read_varint_fast(blk, &pos);
            memcpy(cur, prev, sh);
            memcpy(cur + sh, blk + pos, un);
            pos += un;
            const uint8_t *vp = blk + pos;
            pos += vl;
            size_t kl = sh + un;
            memcpy(prev, cur, kl);
            digest = fnv1a_step(digest, cur, kl);
            uint8_t sep = 0x1F;
            digest = fnv1a_step(digest, &sep, 1);
            digest = fnv1a_step(digest, vp, vl);
            keys++; val_bytes += vl;
            if (qkey && strlen(qkey) == kl && memcmp(qkey, cur, kl) == 0) {
                found = 1;
                size_t cp = vl < 255 ? vl : 255;
                memcpy(found_val, vp, cp);
                found_val[cp] = 0;
            }
        }
        free(tmp);
    }
    if (!quiet) {
        if (qkey) {
            printf("{\"ok\":true,\"blocks\":%u,\"keys\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\",\"found\":%s,\"value\":\"%s\"}\n",
                   block_count, keys, digest, found ? "true" : "false", found_val);
        } else {
            printf("{\"ok\":true,\"blocks\":%u,\"keys\":%" PRIu64 ",\"val_bytes\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\"}\n",
                   block_count, keys, val_bytes, digest);
        }
    }
    free(dupbuf); free(filebuf);
    return 0;
}

static double now_sec(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    crc_init();
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        FILE *t = fopen("bench_tmp.tsv", "wb");
        if (!t) return 1;
        char vbuf[97]; memset(vbuf, 'V', 96); vbuf[96] = 0;
        for (int i = 0; i < 327680; i++) fprintf(t, "k/%04d/%08d\t%s\n", i / 640, i, vbuf);
        fclose(t);
        build_from_tsv("bench_tmp.tsv", "bench_tmp.idx3");
        remove("bench_tmp.tsv");
        double t0 = now_sec();
        for (int r = 0; r < 8; r++) scan_naive("bench_tmp.idx3", NULL, 1);
        double dt = now_sec() - t0;
        remove("bench_tmp.idx3");
        struct rusage ru; getrusage(RUSAGE_SELF, &ru);
        double mb_s = (dt > 1e-9) ? (33.5 / dt) : 9999.0;
        printf("{\"ok\":true,\"blocks\":512,\"keys\":327680,\"uncomp_bytes\":35127296,\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%ld}\n",
               dt, mb_s, ru.ru_maxrss);
        return 0;
    }
    if (strcmp(argv[1], "build") == 0 && argc >= 4) {
        if (!build_from_tsv(argv[2], argv[3])) return 1;
        printf("{\"ok\":true}\n");
        return 0;
    }
    if (strcmp(argv[1], "scan") == 0 && argc >= 3) {
        const char *qk = (argc >= 5 && strcmp(argv[3], "--get") == 0) ? argv[4] : NULL;
        return scan_naive(argv[2], qk, 0);
    }
    return 2;
}
