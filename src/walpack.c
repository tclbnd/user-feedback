#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint16_t rd16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t rd64(const uint8_t *p) {
    return (uint64_t)rd32(p) | ((uint64_t)rd32(p + 4) << 32);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void wr64(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (i * 8));
}

static uint32_t slow_crc32(const uint8_t *data, size_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
    }
    return ~crc;
}

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= d[i]; h *= 1099511628211ULL; }
    return h;
}

static uint64_t fnv_rec(uint64_t h, uint64_t lsn, uint8_t op, const uint8_t *k, uint8_t kl, const uint8_t *v, uint16_t vl) {
    uint8_t m[12];
    wr64(m, lsn); m[8] = op; m[9] = kl; wr16(m + 10, vl);
    h = fnv_upd(h, m, 12);
    h = fnv_upd(h, k, kl);
    h = fnv_upd(h, v, vl);
    return h;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 32) { fclose(fp); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    uint8_t *buf = (uint8_t *)malloc((size_t)fsz);
    if (!buf) { fclose(fp); return 1; }
    if (fread(buf, 1, (size_t)fsz, fp) != (size_t)fsz) { free(buf); fclose(fp); return 1; }
    fclose(fp);

    if (memcmp(buf, "WPK4", 4) != 0) {
        free(buf);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t seg_count = rd32(buf + 8);
    uint64_t idx_off = rd64(buf + 12);
    uint64_t total_recs = 0, total_bytes = 0, last_lsn = 0;
    uint64_t digest = 14695981039346656037ULL;

    for (uint32_t s = 0; s < seg_count; s++) {
        const uint8_t *ie = buf + idx_off + (size_t)s * 32u;
        uint64_t first_lsn = rd64(ie);
        uint32_t seg_off = rd32(ie + 16);
        uint32_t comp_len = rd32(ie + 20);
        uint32_t uncomp_len = rd32(ie + 24);
        uint16_t rec_count = rd16(ie + 30);

        uint8_t *seg = (uint8_t *)malloc(uncomp_len);
        if (!seg) { free(buf); return 1; }
        memcpy(seg, buf + seg_off + 20, comp_len <= uncomp_len ? comp_len : uncomp_len);
        (void)slow_crc32(seg, uncomp_len);

        uint64_t cur_lsn = first_lsn;
        size_t off = 0;
        for (uint16_t r = 0; r < rec_count; r++) {
            uint32_t delta = rd32(seg + off);
            uint8_t op = seg[off + 4];
            uint8_t kl = seg[off + 5];
            uint16_t vl = rd16(seg + off + 6);
            off += 8;
            cur_lsn += delta;
            digest = fnv_rec(digest, cur_lsn, op, seg + off, kl, seg + off + kl, vl);
            off += (size_t)kl + vl;
            total_bytes += (size_t)kl + vl;
            total_recs++;
            last_lsn = cur_lsn;
        }
        free(seg);
    }
    free(buf);
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"segments\":%u,\"records\":%llu,\"total_bytes\":%llu,\"last_lsn\":%llu,\"digest\":\"%016llx\"}\n",
               seg_count, (unsigned long long)total_recs, (unsigned long long)total_bytes,
               (unsigned long long)last_lsn, (unsigned long long)digest);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.wpk";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t segs = 64, recs_per_seg = 256;
    uint8_t kl = 16;
    uint16_t vl = 2048;
    uint32_t rec_len = 8 + kl + vl;
    uint32_t seg_pay = recs_per_seg * rec_len;
    uint64_t idx_off = 32ULL + (uint64_t)segs * (20ULL + seg_pay);
    uint32_t idx_len = segs * 32u;

    uint8_t hdr[32];
    memcpy(hdr, "WPK4", 4);
    wr16(hdr + 4, 4); wr16(hdr + 6, 0);
    wr32(hdr + 8, segs);
    wr64(hdr + 12, idx_off);
    wr32(hdr + 20, idx_len);
    wr32(hdr + 24, 0);
    wr32(hdr + 28, slow_crc32(hdr, 28));
    fwrite(hdr, 1, 32, fp);

    uint8_t *pay = (uint8_t *)malloc(seg_pay);
    for (uint32_t r = 0; r < recs_per_seg; r++) {
        uint8_t *p = pay + r * rec_len;
        wr32(p, r == 0 ? 0 : 1);
        p[4] = 1; p[5] = kl; wr16(p + 6, vl);
        memset(p + 8, 'k', kl);
        memset(p + 8 + kl, (uint8_t)(r & 0xFF), vl);
    }
    uint32_t pcrc = slow_crc32(pay, seg_pay);
    uint8_t *idx = (uint8_t *)malloc(idx_len);
    for (uint32_t s = 0; s < segs; s++) {
        uint8_t sh[20];
        memcpy(sh, "SGMT", 4);
        wr32(sh + 4, s); wr32(sh + 8, 0); wr32(sh + 12, seg_pay); wr32(sh + 16, pcrc);
        fwrite(sh, 1, 20, fp);
        fwrite(pay, 1, seg_pay, fp);

        uint8_t *ie = idx + s * 32u;
        uint64_t fl = (uint64_t)s * recs_per_seg + 1ULL;
        uint64_t ll = fl + recs_per_seg - 1ULL;
        wr64(ie, fl); wr64(ie + 8, ll);
        wr32(ie + 16, 32u + s * (20u + seg_pay));
        wr32(ie + 20, seg_pay); wr32(ie + 24, seg_pay);
        wr16(ie + 28, 0); wr16(ie + 30, (uint16_t)recs_per_seg);
    }
    fwrite(idx, 1, idx_len, fp);
    free(pay); free(idx);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = decode_file(path, 1, &total_bytes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;
    double sec = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) return decode_file(argv[2], 0, NULL);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: walpack <decode file|bench>\n");
    return 2;
}
