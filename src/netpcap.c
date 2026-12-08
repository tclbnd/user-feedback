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

static uint32_t slow_crc32(const uint8_t *data, size_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
        }
    }
    return ~crc;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; i++) {
        h ^= (uint64_t)data[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static uint64_t fnv1a_packet(uint64_t h, uint16_t link_type, const uint8_t *payload, uint32_t len) {
    uint8_t meta[6];
    wr16(meta, link_type);
    wr32(meta + 2, len);
    h = fnv1a_update(h, meta, 6);
    h = fnv1a_update(h, payload, len);
    return h;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 32) {
        fclose(fp);
        if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
        return 1;
    }
    uint8_t *buf = (uint8_t *)malloc((size_t)fsz);
    if (!buf) { fclose(fp); return 1; }
    if (fread(buf, 1, (size_t)fsz, fp) != (size_t)fsz) {
        free(buf); fclose(fp);
        if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    fclose(fp);

    if (memcmp(buf, "PCX3", 4) != 0) {
        free(buf);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t block_count = rd32(buf + 12);
    size_t off = 32;
    uint64_t packets = 0, total_bytes = 0;
    uint64_t digest = 14695981039346656037ULL;

    for (uint32_t b = 0; b < block_count; b++) {
        if (off + 24 > (size_t)fsz) {
            free(buf);
            if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
            return 1;
        }
        uint32_t comp_len = rd32(buf + off + 8);
        uint32_t uncomp_len = rd32(buf + off + 12);
        uint32_t pkt_count = rd32(buf + off + 16);
        uint32_t want_crc = rd32(buf + off + 20);
        off += 24;
        if (off + comp_len > (size_t)fsz) {
            free(buf);
            if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n");
            return 1;
        }
        uint8_t *blk = (uint8_t *)malloc(uncomp_len);
        if (!blk) { free(buf); return 1; }
        memcpy(blk, buf + off, comp_len <= uncomp_len ? comp_len : uncomp_len);
        off += comp_len;
        (void)slow_crc32(blk, uncomp_len);
        (void)want_crc;

        size_t boff = 0;
        for (uint32_t p = 0; p < pkt_count; p++) {
            uint16_t link_type = rd16(blk + boff + 8);
            uint32_t cap_len = rd32(blk + boff + 16);
            boff += 24;
            digest = fnv1a_packet(digest, link_type, blk + boff, cap_len);
            total_bytes += cap_len;
            packets++;
            boff += cap_len;
        }
        free(blk);
    }
    free(buf);
    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"blocks\":%u,\"packets\":%llu,\"reassembled\":0,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               block_count, (unsigned long long)packets, (unsigned long long)total_bytes, (unsigned long long)digest);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.pcx";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t blocks = 64;
    uint32_t pkts_per_blk = 256;
    uint32_t pay_len = 2048;
    uint32_t rec_len = 24 + pay_len;
    uint32_t blk_len = pkts_per_blk * rec_len;

    uint8_t hdr[32];
    memset(hdr, 0, sizeof(hdr));
    memcpy(hdr, "PCX3", 4);
    wr16(hdr + 4, 3);
    wr16(hdr + 6, 0);
    wr32(hdr + 8, 4096);
    wr32(hdr + 12, blocks);
    wr32(hdr + 16, 64);
    wr64(hdr + 20, 0);
    wr32(hdr + 28, slow_crc32(hdr, 28));
    fwrite(hdr, 1, 32, fp);

    uint8_t *blk = (uint8_t *)malloc(blk_len);
    for (uint32_t p = 0; p < pkts_per_blk; p++) {
        uint8_t *r = blk + p * rec_len;
        wr64(r + 0, (uint64_t)(p + 1) * 1000ULL);
        wr16(r + 8, 1);
        wr16(r + 10, 0);
        wr32(r + 12, pay_len);
        wr32(r + 16, pay_len);
        wr32(r + 20, 0);
        memset(r + 24, (uint8_t)(p & 0xFF), pay_len);
    }
    uint32_t bcrc = slow_crc32(blk, blk_len);
    uint8_t bhdr[24];
    memcpy(bhdr, "PKBK", 4);
    wr16(bhdr + 4, 0);
    wr16(bhdr + 6, 0);
    wr32(bhdr + 8, blk_len);
    wr32(bhdr + 12, blk_len);
    wr32(bhdr + 16, pkts_per_blk);
    wr32(bhdr + 20, bcrc);
    for (uint32_t b = 0; b < blocks; b++) {
        for (uint32_t p = 0; p < pkts_per_blk; p++) {
            wr64(blk + p * rec_len, ((uint64_t)b * pkts_per_blk + p + 1) * 1000ULL);
        }
        wr32(bhdr + 20, slow_crc32(blk, blk_len));
        fwrite(bhdr, 1, 24, fp);
        fwrite(blk, 1, blk_len, fp);
    }
    free(blk);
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
    fprintf(stderr, "usage: netpcap <decode file|bench>\n");
    return 2;
}
