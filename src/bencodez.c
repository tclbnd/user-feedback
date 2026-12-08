#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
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

static int parse_naive(const uint8_t *s, size_t n, size_t *pos, uint64_t *nodes) {
    if (*pos >= n) return -1;
    uint8_t c = s[*pos];
    (*nodes)++;
    if (c == 'i') {
        (*pos)++;
        while (*pos < n && s[*pos] != 'e') (*pos)++;
        if (*pos >= n) return -1;
        (*pos)++;
        return 0;
    }
    if (c == 'l' || c == 'd') {
        (*pos)++;
        while (*pos < n && s[*pos] != 'e') {
            if (parse_naive(s, n, pos, nodes) != 0) return -1;
        }
        if (*pos >= n) return -1;
        (*pos)++;
        return 0;
    }
    if (c >= '0' && c <= '9') {
        size_t len = 0;
        while (*pos < n && s[*pos] >= '0' && s[*pos] <= '9') { len = len * 10 + (s[*pos] - '0'); (*pos)++; }
        if (*pos >= n || s[*pos] != ':') return -1;
        (*pos)++;
        if (*pos + len > n) return -1;
        *pos += len;
        return 0;
    }
    return -1;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 24) { fclose(fp); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    uint8_t *buf = (uint8_t *)malloc((size_t)fsz);
    if (!buf) { fclose(fp); return 1; }
    if (fread(buf, 1, (size_t)fsz, fp) != (size_t)fsz) { free(buf); fclose(fp); return 1; }
    fclose(fp);

    if (memcmp(buf, "BCZ2", 4) != 0) {
        free(buf);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t frame_count = rd32(buf + 8);
    size_t off = 24;
    uint64_t nodes = 0, total_bytes = 0;
    uint64_t digest = 14695981039346656037ULL;

    for (uint32_t f = 0; f < frame_count; f++) {
        if (off + 20 > (size_t)fsz) { free(buf); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint32_t clen = rd32(buf + off + 8);
        uint32_t ulen = rd32(buf + off + 12);
        off += 20;
        if (off + clen > (size_t)fsz) { free(buf); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
        uint8_t *pay = (uint8_t *)malloc(ulen);
        if (!pay) { free(buf); return 1; }
        memcpy(pay, buf + off, clen <= ulen ? clen : ulen);
        off += clen;
        (void)slow_crc32(pay, ulen);
        size_t pos = 0;
        if (parse_naive(pay, ulen, &pos, &nodes) != 0) {
            free(pay); free(buf);
            if (!silent) printf("{\"ok\":false,\"error\":\"BAD_SYNTAX\"}\n");
            return 1;
        }
        digest = fnv_upd(digest, pay, ulen);
        total_bytes += ulen;
        free(pay);
    }
    free(buf);
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               frame_count, (unsigned long long)nodes, (unsigned long long)total_bytes, (unsigned long long)digest);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.bcz";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t frames = 66;
    // Build a ~512 KiB canonical bencode list frame
    size_t cap = 600000;
    uint8_t *frm = (uint8_t *)malloc(cap);
    size_t len = 0;
    frm[len++] = 'l';
    char chunk[2100];
    int cl = snprintf(chunk, sizeof(chunk), "d3:key4:item3:numi123456e3:val2000:");
    memset(chunk + cl, 'A', 2000);
    chunk[cl + 2000] = 'e';
    size_t item_len = (size_t)cl + 2001u;
    for (int i = 0; i < 256; i++) {
        memcpy(frm + len, chunk, item_len);
        len += item_len;
    }
    frm[len++] = 'e';

    uint8_t hdr[24];
    memcpy(hdr, "BCZ2", 4);
    wr16(hdr + 4, 2); wr16(hdr + 6, 0);
    wr32(hdr + 8, frames);
    wr32(hdr + 12, 65536);
    wr32(hdr + 16, 0);
    wr32(hdr + 20, slow_crc32(hdr, 20));
    fwrite(hdr, 1, 24, fp);

    uint32_t fcrc = slow_crc32(frm, len);
    uint8_t fh[20];
    memcpy(fh, "BFRM", 4);
    wr16(fh + 4, 0); wr16(fh + 6, 0);
    wr32(fh + 8, (uint32_t)len);
    wr32(fh + 12, (uint32_t)len);
    wr32(fh + 16, fcrc);
    for (uint32_t f = 0; f < frames; f++) {
        fwrite(fh, 1, 20, fp);
        fwrite(frm, 1, len, fp);
    }
    free(frm);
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
    fprintf(stderr, "usage: bencodez <decode file|bench>\n");
    return 2;
}
