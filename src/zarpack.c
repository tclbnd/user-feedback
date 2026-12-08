#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint16_t rd16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void wr64(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (i * 8));
}

static uint32_t slow_crc32(const uint8_t *d, size_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) {
        crc ^= d[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
    }
    return ~crc;
}

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= d[i]; h *= 1099511628211ULL; }
    return h;
}

static uint64_t fnv_entry(uint64_t h, uint8_t kind, uint16_t mode, const uint8_t *path, uint16_t plen,
                          const uint8_t *tgt, uint16_t tlen, const uint8_t *data, uint32_t ulen) {
    uint8_t m[11];
    m[0] = kind; wr16(m + 1, mode); wr16(m + 3, plen); wr16(m + 5, tlen); wr32(m + 7, ulen);
    h = fnv_upd(h, m, 11);
    h = fnv_upd(h, path, plen);
    h = fnv_upd(h, tgt, tlen);
    h = fnv_upd(h, data, ulen);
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

    if (memcmp(buf, "ZAR5", 4) != 0) {
        free(buf);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t entry_count = rd32(buf + 8);
    size_t off = 32;
    uint64_t files = 0, links = 0, total_bytes = 0;
    uint64_t digest = 14695981039346656037ULL;

    for (uint32_t e = 0; e < entry_count; e++) {
        if (off + 32 > (size_t)fsz) { free(buf); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint8_t kind = buf[off + 4];
        uint16_t mode = rd16(buf + off + 6);
        uint16_t plen = rd16(buf + off + 8);
        uint16_t tlen = rd16(buf + off + 10);
        uint32_t clen = rd32(buf + off + 12);
        uint32_t ulen = rd32(buf + off + 16);
        off += 32;
        const uint8_t *ep = buf + off; off += plen;
        const uint8_t *et = buf + off; off += tlen;
        uint8_t *data = ulen ? (uint8_t *)malloc(ulen) : NULL;
        if (ulen) memcpy(data, buf + off, clen <= ulen ? clen : ulen);
        off += clen;
        if (kind == 1) {
            (void)slow_crc32(data, ulen);
            files++;
            total_bytes += ulen;
        } else if (kind == 3 || kind == 4) {
            links++;
        }
        digest = fnv_entry(digest, kind, mode, ep, plen, et, tlen, data, ulen);
        free(data);
    }
    free(buf);
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"entries\":%u,\"files\":%llu,\"links\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               entry_count, (unsigned long long)files, (unsigned long long)links,
               (unsigned long long)total_bytes, (unsigned long long)digest);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.zar";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t count = 64;
    uint32_t fsz = 524288u;
    uint8_t hdr[32];
    memcpy(hdr, "ZAR5", 4);
    wr16(hdr + 4, 5); wr16(hdr + 6, 0);
    wr32(hdr + 8, count);
    wr32(hdr + 12, 67108864u);
    wr32(hdr + 16, 8);
    wr64(hdr + 20, 0);
    wr32(hdr + 28, slow_crc32(hdr, 28));
    fwrite(hdr, 1, 32, fp);

    uint8_t *data = (uint8_t *)malloc(fsz);
    for (uint32_t i = 0; i < fsz; i++) data[i] = (uint8_t)((i * 31u + 7u) & 0xFFu);
    uint32_t dcrc = slow_crc32(data, fsz);
    for (uint32_t i = 0; i < count; i++) {
        char name[32];
        int nlen = snprintf(name, sizeof(name), "pkg/file_%03u.bin", i);
        uint8_t eh[32];
        memcpy(eh, "ZENT", 4);
        eh[4] = 1; eh[5] = 0;
        wr16(eh + 6, 0644);
        wr16(eh + 8, (uint16_t)nlen);
        wr16(eh + 10, 0);
        wr32(eh + 12, fsz);
        wr32(eh + 16, fsz);
        wr64(eh + 20, 1700000000ULL + i);
        wr32(eh + 28, dcrc);
        fwrite(eh, 1, 32, fp);
        fwrite(name, 1, (size_t)nlen, fp);
        fwrite(data, 1, fsz, fp);
    }
    free(data);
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
    fprintf(stderr, "usage: zarpack <decode file|bench>\n");
    return 2;
}
