#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MAX_TARGET_LEN 262144u
#define MAX_TOTAL_OUT 268435456u
#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

static uint32_t plain_crc32(const uint8_t *d, size_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) {
        crc ^= d[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
    }
    return ~crc;
}

static uint16_t rd16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= d[i]; h *= FNV_PRIME; }
    return h;
}

static void lz77_expand(const uint8_t *src, size_t slen, uint8_t *dst, size_t dlen) {
    size_t sp = 0, dp = 0;
    while (dp < dlen && sp < slen) {
        uint8_t ctrl = src[sp++];
        for (int bit = 0; bit < 8 && dp < dlen; bit++) {
            if ((ctrl >> bit) & 1u) {
                uint32_t tok = (uint32_t)src[sp] | ((uint32_t)src[sp + 1] << 8) | ((uint32_t)src[sp + 2] << 16);
                sp += 3u;
                size_t dist = (size_t)(tok >> 6);
                size_t len = (size_t)(tok & 0x3Fu) + 3u;
                for (size_t k = 0; k < len; k++) { dst[dp] = dst[dp - dist]; dp++; }
            } else {
                dst[dp++] = src[sp++];
            }
        }
    }
}

static uint32_t take_varint(const uint8_t *s, size_t *pos) {
    uint32_t v = 0;
    int shift = 0;
    for (;;) {
        uint8_t b = s[(*pos)++];
        v |= (uint32_t)(b & 0x7Fu) << shift;
        shift += 7;
        if ((b & 0x80u) == 0u) break;
    }
    return v;
}

typedef struct {
    uint32_t version_id;
    uint32_t target_len;
    uint8_t *image;
} Version;

static int apply_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) { if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 32) { fclose(fp); if (!silent) printf("{\"ok\":false,\"error\":\"TRUNCATED\"}\n"); return 1; }
    uint8_t *file = (uint8_t *)malloc((size_t)fsz);
    if (!file) { fclose(fp); return 1; }
    if (fread(file, 1, (size_t)fsz, fp) != (size_t)fsz) { free(file); fclose(fp); return 1; }
    fclose(fp);

    if (memcmp(file, "DFP2", 4) != 0) {
        free(file);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint32_t patch_count = rd32(file + 8);
    uint32_t base_len = rd32(file + 12);
    if (plain_crc32(file, 28) != rd32(file + 28)) {
        free(file);
        if (!silent) printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n");
        return 1;
    }

    const uint8_t *base = file + 32 + 12;
    size_t off = 32u + 12u + base_len;
    Version *vers = (Version *)calloc(patch_count ? patch_count : 1u, sizeof(Version));
    uint8_t *target = NULL;
    uint64_t ops_done = 0, produced = 0;
    uint64_t digest = FNV_OFFSET;

    for (uint32_t i = 0; i < patch_count; i++) {
        const uint8_t *rh = file + off;
        uint16_t codec = rd16(rh + 4);
        uint32_t version_id = rd32(rh + 8);
        uint32_t parent_id = rd32(rh + 12);
        uint32_t op_count = rd32(rh + 16);
        uint32_t ops_len = rd32(rh + 20);
        uint32_t ins_comp_len = rd32(rh + 24);
        uint32_t ins_raw_len = rd32(rh + 28);
        uint32_t target_len = rd32(rh + 32);
        uint32_t target_crc = rd32(rh + 36);
        off += 40u;

        const uint8_t *ops = file + off;
        const uint8_t *comp = ops + ops_len;
        off += (size_t)ops_len + (size_t)ins_comp_len;

        uint8_t *ins = NULL;
        if (ins_raw_len > 0u) {
            ins = (uint8_t *)malloc(ins_raw_len);
            if (codec == 1u) {
                lz77_expand(comp, ins_comp_len, ins, ins_raw_len);
            } else {
                memcpy(ins, comp, ins_comp_len);
            }
        }

        if (plain_crc32(base, base_len) != rd32(file + 32 + 8)) {
            free(ins);
            for (uint32_t j = 0; j < patch_count; j++) free(vers[j].image);
            free(vers); free(file);
            if (!silent) printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n");
            return 1;
        }

        const uint8_t *parent = base;
        uint32_t parent_len = base_len;
        for (uint32_t j = 0; j < i; j++) {
            if (vers[j].version_id == parent_id && vers[j].image) {
                parent = vers[j].image;
                parent_len = vers[j].target_len;
                break;
            }
        }

        size_t cap = 0, out = 0, pos = 0, ins_pos = 0;
        target = NULL;
        for (uint32_t k = 0; k < op_count; k++) {
            uint8_t opcode = ops[pos++];
            uint32_t len = 0, src_off = 0;
            if (opcode == 0x01u) {
                src_off = take_varint(ops, &pos);
                len = take_varint(ops, &pos);
                if (src_off + len > parent_len) {
                    len = src_off < parent_len ? parent_len - src_off : 0u;
                }
            } else if (opcode == 0x02u) {
                len = take_varint(ops, &pos);
                if (ins_pos + len > ins_raw_len) len = (uint32_t)(ins_raw_len - ins_pos);
            } else if (opcode == 0x03u) {
                len = take_varint(ops, &pos);
            } else {
                free(ins);
                for (uint32_t j = 0; j < patch_count; j++) free(vers[j].image);
                free(vers); free(file);
                if (!silent) printf("{\"ok\":false,\"error\":\"BAD_OPCODE\"}\n");
                return 1;
            }
            cap = out + len;
            target = (uint8_t *)realloc(target, cap ? cap : 1u);
            if (opcode == 0x01u) {
                for (uint32_t t = 0; t < len; t++) target[out + t] = parent[src_off + t];
            } else if (opcode == 0x02u) {
                for (uint32_t t = 0; t < len; t++) target[out + t] = ins[ins_pos + t];
                ins_pos += len;
            } else {
                memset(target + out, 0, len);
            }
            out += len;
        }
        free(ins);
        ops_done += op_count;

        if (plain_crc32(target, out) != target_crc) {
            free(target);
            for (uint32_t j = 0; j < patch_count; j++) free(vers[j].image);
            free(vers); free(file);
            if (!silent) printf("{\"ok\":false,\"error\":\"BAD_CRC\"}\n");
            return 1;
        }
        digest = fnv_upd(digest, target, out);
        produced += out;
        vers[i].version_id = version_id;
        vers[i].target_len = target_len;
        vers[i].image = target;
        target = NULL;
    }

    for (uint32_t j = 0; j < patch_count; j++) free(vers[j].image);
    free(vers);
    free(file);
    if (out_bytes) *out_bytes = produced;
    if (!silent) {
        printf("{\"ok\":true,\"patches\":%u,\"ops\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               patch_count, (unsigned long long)ops_done, (unsigned long long)produced,
               (unsigned long long)digest);
    }
    return 0;
}

static size_t put_varint(uint8_t *p, uint32_t v) {
    size_t k = 0;
    while (v >= 0x80u) { p[k++] = (uint8_t)(v | 0x80u); v >>= 7; }
    p[k++] = (uint8_t)v;
    return k;
}

static int run_bench(void) {
    const char *path = "bench_tmp.dfp";
    const uint32_t base_len = 262144u;
    const uint32_t patches = 160u;
    const uint32_t target_len = 212992u;
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;

    uint8_t *base = (uint8_t *)malloc(base_len);
    if (!base) { fclose(fp); return 1; }
    for (uint32_t i = 0; i < base_len; i++) base[i] = (uint8_t)(i * 31u + (i >> 5));

    uint8_t hdr[32];
    memcpy(hdr, "DFP2", 4);
    wr16(hdr + 4, 2); wr16(hdr + 6, 0);
    wr32(hdr + 8, patches);
    wr32(hdr + 12, base_len);
    wr32(hdr + 16, MAX_TARGET_LEN);
    wr32(hdr + 20, MAX_TOTAL_OUT);
    wr32(hdr + 24, 0);
    wr32(hdr + 28, plain_crc32(hdr, 28));
    fwrite(hdr, 1, sizeof(hdr), fp);

    uint8_t bh[12];
    memcpy(bh, "DBAS", 4);
    wr32(bh + 4, base_len);
    wr32(bh + 8, plain_crc32(base, base_len));
    fwrite(bh, 1, sizeof(bh), fp);
    fwrite(base, 1, base_len, fp);

    uint8_t *cur = (uint8_t *)malloc(target_len);
    uint8_t *prev = (uint8_t *)malloc(base_len > target_len ? base_len : target_len);
    if (!cur || !prev) { free(base); free(cur); free(prev); fclose(fp); return 1; }
    memcpy(prev, base, base_len);

    const uint32_t chunk = 16384u;
    const uint32_t chunks = target_len / chunk;
    for (uint32_t i = 0; i < patches; i++) {
        uint8_t ops[256];
        size_t ol = 0;
        uint32_t cl = 0;
        for (uint32_t k = 0; k + 1u < chunks; k++) {
            uint32_t src = k * chunk;
            ops[ol++] = 0x01u; ol += put_varint(ops + ol, src); ol += put_varint(ops + ol, chunk);
            memcpy(cur + cl, prev + src, chunk);
            cl += chunk;
        }
        ops[ol++] = 0x03u; ol += put_varint(ops + ol, chunk);
        memset(cur + cl, 0, chunk);
        cl += chunk;

        uint8_t rh[40];
        memcpy(rh, "DPAT", 4);
        wr16(rh + 4, 0); wr16(rh + 6, 0);
        wr32(rh + 8, i + 1u);
        wr32(rh + 12, i);
        wr32(rh + 16, chunks);
        wr32(rh + 20, (uint32_t)ol);
        wr32(rh + 24, 0u);
        wr32(rh + 28, 0u);
        wr32(rh + 32, target_len);
        wr32(rh + 36, plain_crc32(cur, target_len));
        fwrite(rh, 1, sizeof(rh), fp);
        fwrite(ops, 1, ol, fp);

        memcpy(prev, cur, target_len);
    }
    free(base); free(cur); free(prev);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = apply_file(path, 1, &total_bytes);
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
    if (argc == 3 && strcmp(argv[1], "apply") == 0) return apply_file(argv[2], 0, NULL);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: diffpack <apply file|bench>\n");
    return 2;
}
