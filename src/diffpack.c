/*
 * diffpack ("DFP2") - strict, streaming incremental patch assembler.
 *
 * The container format and error-code contract are documented in README.md.
 * Nothing in the archive is trusted: every length, offset, version link,
 * varint and compressed bit is validated before it is used, so malformed
 * input is rejected with a defined error code instead of crashing.
 *
 * The archive is read incrementally (never slurped whole), target images
 * are produced into a small reusable buffer pool, and only the historical
 * version images still referenced by a later patch are retained.  That
 * keeps peak resident memory bounded while a slice-by-8 CRC32 keeps the
 * expansion loop fast.
 */
#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>
#include <sys/types.h>

#define MAX_PATCH_COUNT    1024u
#define MAX_BASE_LEN       1048576u
#define MAX_TARGET_LEN     262144u
#define MAX_TOTAL_OUT      268435456u
#define MAX_LIVE_VERSIONS  4u
#define MAX_OP_LEN         262144u

#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME  1099511628211ULL

/* ------------------------------------------------------------------ */
/* Little-endian field helpers.                                        */
/* ------------------------------------------------------------------ */
static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t rd16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

/* ------------------------------------------------------------------ */
/* CRC32 (IEEE, reflected) - slice-by-8 for throughput.                */
/* ------------------------------------------------------------------ */
static uint32_t g_crc_tab[8][256];
static int g_crc_ready;

static void crc_init(void) {
    for (uint32_t n = 0; n < 256u; n++) {
        uint32_t c = n;
        for (int k = 0; k < 8; k++) {
            uint32_t mask = (uint32_t)0 - (c & 1u);
            c = (c >> 1) ^ (0xEDB88320u & mask);
        }
        g_crc_tab[0][n] = c;
    }
    for (int i = 1; i < 8; i++)
        for (uint32_t n = 0; n < 256u; n++) {
            uint32_t c = g_crc_tab[i - 1][n];
            g_crc_tab[i][n] = (c >> 8) ^ g_crc_tab[0][c & 0xFFu];
        }
    g_crc_ready = 1;
}

static uint32_t crc32_fast(const uint8_t *d, size_t n) {
    if (!g_crc_ready) crc_init();
    uint32_t c = 0xFFFFFFFFu;
    while (n >= 8u) {
        uint32_t w0 = rd32(d), w1 = rd32(d + 4);
        c ^= w0;
        c = g_crc_tab[7][c & 0xFFu] ^ g_crc_tab[6][(c >> 8) & 0xFFu] ^
            g_crc_tab[5][(c >> 16) & 0xFFu] ^ g_crc_tab[4][(c >> 24) & 0xFFu] ^
            g_crc_tab[3][w1 & 0xFFu] ^ g_crc_tab[2][(w1 >> 8) & 0xFFu] ^
            g_crc_tab[1][(w1 >> 16) & 0xFFu] ^ g_crc_tab[0][(w1 >> 24) & 0xFFu];
        d += 8;
        n -= 8;
    }
    while (n--)
        c = g_crc_tab[0][(c ^ *d++) & 0xFFu] ^ (c >> 8);
    return ~c;
}

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= d[i];
        h *= FNV_PRIME;
    }
    return h;
}

static int apply_file(const char *path, int silent, uint64_t *out_bytes);

/* ------------------------------------------------------------------ */
/* Reusable target-buffer pool.  Every buffer has capacity max_target. */
/* At most 4 historical images are retained; plus one live target and */
/* a few pooled spares, so total allocation stays small and fixed.     */
/* ------------------------------------------------------------------ */
#define POOL_FREE_MAX 4

static uint8_t *g_pool[POOL_FREE_MAX];
static int g_pool_n;
static uint32_t g_pool_cap;

static uint8_t *pool_get(void) {
    if (g_pool_n > 0) return g_pool[--g_pool_n];
    return (uint8_t *)malloc(g_pool_cap ? g_pool_cap : 1u);
}
static void pool_put(uint8_t *p) {
    if (!p) return;
    if (g_pool_n < POOL_FREE_MAX) g_pool[g_pool_n++] = p;
    else free(p);
}
static void pool_reset(void) {
    for (int i = 0; i < g_pool_n; i++) free(g_pool[i]);
    g_pool_n = 0;
}

/* ------------------------------------------------------------------ */
/* LZ77 bit-stream expansion with strict bounds checks.                 */
/* Returns 0 on success, -1 on any malformed input (BAD_LZ).            */
/* ------------------------------------------------------------------ */
static int lz77_expand(const uint8_t *src, size_t slen, uint8_t *dst, size_t dlen) {
    size_t sp = 0, dp = 0;

    while (dp < dlen) {
        if (sp >= slen) return -1;              /* truncated control mask */
        uint8_t ctrl = src[sp++];
        int bit;
        for (bit = 0; bit < 8; bit++) {
            if ((ctrl >> bit) & 1u) {           /* back-reference token */
                if (sp + 3u > slen) return -1;  /* truncated token */
                uint32_t tok = (uint32_t)src[sp] |
                               ((uint32_t)src[sp + 1] << 8) |
                               ((uint32_t)src[sp + 2] << 16);
                sp += 3u;
                size_t dist = (size_t)(tok >> 6);
                size_t blen = (size_t)(tok & 0x3Fu) + 3u;
                if (dist == 0u || dist > 4096u) return -1;  /* zero / >window */
                if (dist > dp) return -1;                  /* before output */
                if ((uint64_t)dp + (uint64_t)blen > (uint64_t)dlen) return -1;
                for (size_t k = 0; k < blen; k++) {
                    dst[dp] = dst[dp - dist];
                    dp++;
                }
            } else {                            /* literal byte */
                if (sp >= slen) return -1;      /* truncated literal */
                dst[dp++] = src[sp++];
            }
            if (dp >= dlen) break;
        }
        if (dp >= dlen) {
            /* Unused bits of the final control mask must all be zero. */
            if (bit < 7 && (uint32_t)(ctrl >> (bit + 1)) != 0u) return -1;
            break;
        }
    }

    if (dp != dlen) return -1;
    if (sp != slen) return -1;                  /* extra input bytes */
    return 0;
}

/* ------------------------------------------------------------------ */
/* Benchmark: synthesize a large multi-version chain, then time the    */
/* strict assembler on it and report throughput.                       */
/* ------------------------------------------------------------------ */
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
    uint8_t *cur = (uint8_t *)malloc(target_len);
    uint8_t *prev = (uint8_t *)malloc(target_len > base_len ? target_len : base_len);
    if (!base || !cur || !prev) {
        free(base); free(cur); free(prev); fclose(fp); return 1;
    }
    for (uint32_t i = 0; i < base_len; i++) base[i] = (uint8_t)(i * 31u + (i >> 5));

    uint8_t hdr[32];
    memcpy(hdr, "DFP2", 4);
    wr16(hdr + 4, 2); wr16(hdr + 6, 0);
    wr32(hdr + 8, patches);
    wr32(hdr + 12, base_len);
    wr32(hdr + 16, MAX_TARGET_LEN);
    wr32(hdr + 20, MAX_TOTAL_OUT);
    wr32(hdr + 24, 0);
    wr32(hdr + 28, crc32_fast(hdr, 28));
    fwrite(hdr, 1, sizeof(hdr), fp);

    uint8_t bh[12];
    memcpy(bh, "DBAS", 4);
    wr32(bh + 4, base_len);
    wr32(bh + 8, crc32_fast(base, base_len));
    fwrite(bh, 1, sizeof(bh), fp);
    fwrite(base, 1, base_len, fp);
    memcpy(prev, base, base_len);

    const uint32_t chunk = 16384u;
    const uint32_t chunks = target_len / chunk;
    uint8_t ops[512];

    for (uint32_t i = 0; i < patches; i++) {
        size_t ol = 0;
        uint32_t cl = 0;
        for (uint32_t k = 0; k + 1u < chunks; k++) {
            uint32_t src = k * chunk;
            ops[ol++] = 0x01u;
            ol += put_varint(ops + ol, src);
            ol += put_varint(ops + ol, chunk);
            memcpy(cur + cl, prev + src, chunk);
            cl += chunk;
        }
        ops[ol++] = 0x03u;
        ol += put_varint(ops + ol, chunk);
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
        wr32(rh + 36, crc32_fast(cur, target_len));
        fwrite(rh, 1, sizeof(rh), fp);
        fwrite(ops, 1, ol, fp);

        uint8_t *tmp = prev; prev = cur; cur = tmp;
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

    double sec = (double)(t1.tv_sec - t0.tv_sec) +
                 (double)(t1.tv_nsec - t0.tv_nsec) / 1e9;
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
}/* ------------------------------------------------------------------ */
/* ULEB128 reader: at most 5 bytes, shortest encoding, must fit uint32. */
/* Returns 0 on success, 1 if input is truncated, 2 if malformed.       */
/* ------------------------------------------------------------------ */
static int take_varint(const uint8_t *s, size_t slen, size_t *pos, uint32_t *out) {
    uint32_t v = 0;
    for (int k = 0; k < 5; k++) {
        if (*pos >= slen) return 1;
        uint8_t b = s[(*pos)++];
        if (k == 4) {
            /* Fifth byte may only carry low 4 bits, no continuation, no zero. */
            if ((b & 0xF0u) != 0u || b == 0u) return 2;
            v |= (uint32_t)(b & 0x0Fu) << 28;
            *out = v;
            return 0;
        }
        v |= (uint32_t)(b & 0x7Fu) << (7 * k);
        if ((b & 0x80u) == 0u) {
            if (k > 0 && b == 0u) return 2;     /* redundant zero padding */
            *out = v;
            return 0;
        }
    }
    return 2;                                   /* overlong encoding */
}

static int read_exact(FILE *fp, void *buf, size_t n) {
    return fread(buf, 1, n, fp) == n ? 0 : -1;
}

/* ------------------------------------------------------------------ */
/* Execute one patch's instruction stream into `target`.               */
/* Returns NULL on success or a static error-code string on failure.   */
/* All arithmetic that could wrap is done in 64 bits.                  */
/* ------------------------------------------------------------------ */
static const char *exec_ops(const uint8_t *ops, size_t ops_len,
                            uint32_t op_count,
                            const uint8_t *parent, size_t parent_len,
                            const uint8_t *ins, size_t ins_raw_len,
                            uint8_t *target, size_t target_len) {
    size_t pos = 0;
    uint64_t out = 0;
    size_t ins_pos = 0;

    for (uint32_t k = 0; k < op_count; k++) {
        if (pos >= ops_len) return "TRUNCATED";
        uint8_t opcode = ops[pos++];
        uint32_t a = 0, b = 0;
        int r;

        if (opcode == 0x01u) {                  /* COPY */
            if ((r = take_varint(ops, ops_len, &pos, &a)) != 0)
                return r == 1 ? "TRUNCATED" : "BAD_VARINT";
            if ((r = take_varint(ops, ops_len, &pos, &b)) != 0)
                return r == 1 ? "TRUNCATED" : "BAD_VARINT";
            if (b == 0u || b > MAX_OP_LEN) return "BAD_OP_LEN";
            if ((uint64_t)a + (uint64_t)b > (uint64_t)parent_len)
                return "COPY_RANGE";
            if ((uint64_t)out + (uint64_t)b > (uint64_t)target_len)
                return "BAD_TARGET_LEN";
            memcpy(target + out, parent + a, b);
            out += b;
        } else if (opcode == 0x02u) {           /* INSERT */
            if ((r = take_varint(ops, ops_len, &pos, &b)) != 0)
                return r == 1 ? "TRUNCATED" : "BAD_VARINT";
            if (b == 0u || b > MAX_OP_LEN) return "BAD_OP_LEN";
            if ((uint64_t)ins_pos + (uint64_t)b > (uint64_t)ins_raw_len)
                return "INSERT_UNDERRUN";
            if ((uint64_t)out + (uint64_t)b > (uint64_t)target_len)
                return "BAD_TARGET_LEN";
            memcpy(target + out, ins + ins_pos, b);
            ins_pos += b;
            out += b;
        } else if (opcode == 0x03u) {           /* ZERO */
            if ((r = take_varint(ops, ops_len, &pos, &b)) != 0)
                return r == 1 ? "TRUNCATED" : "BAD_VARINT";
            if (b == 0u || b > MAX_OP_LEN) return "BAD_OP_LEN";
            if ((uint64_t)out + (uint64_t)b > (uint64_t)target_len)
                return "BAD_TARGET_LEN";
            memset(target + out, 0, b);
            out += b;
        } else {
            return "BAD_OPCODE";
        }
    }

    if (pos != ops_len) return "TRAILING_OPS";
    if (ins_pos != ins_raw_len) return "TRAILING_INSERT";
    if (out != (uint64_t)target_len) return "BAD_TARGET_LEN";
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Per-patch metadata gathered by the header prescan.                  */
/* ------------------------------------------------------------------ */
typedef struct {
    uint16_t codec;
    uint32_t version_id;
    uint32_t parent_id;
    uint32_t op_count;
    uint32_t ops_len;
    uint32_t ins_comp_len;
    uint32_t ins_raw_len;
    uint32_t target_len;
    uint32_t target_crc;
    uint64_t data_off;      /* byte offset of the instruction stream */
    int32_t  parent_idx;    /* index of parent patch, or -1 for base */
    int32_t  last_use;      /* last patch index that uses this as parent */
} Meta;

/* ------------------------------------------------------------------ */
/* Main assembler: read a .dfp archive and expand it into versions.    */
/* ------------------------------------------------------------------ */
static int apply_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = NULL;
    uint8_t *base = NULL;
    uint8_t *ops_buf = NULL, *comp_buf = NULL, *ins_buf = NULL;
    Meta *metas = NULL;
    uint8_t **images = NULL;

    const char *err = NULL;

    uint32_t patch_count = 0, base_len = 0, max_target = 0, max_total = 0;
    uint32_t max_ops_len = 0, max_comp_len = 0, max_ins_raw = 0;
    uint64_t fsize = 0, off = 0;
    uint64_t total_out = 0;
    uint64_t digest = FNV_OFFSET;
    uint64_t ops_done = 0;
    int32_t alive = 0;

    crc_init();
    g_pool_n = 0;
    g_pool_cap = 0;

    fp = fopen(path, "rb");
    if (!fp) { err = "IO_ERROR"; goto cleanup; }

    {
        struct stat st;
        if (fstat(fileno(fp), &st) != 0 || st.st_size < 0) { err = "IO_ERROR"; goto cleanup; }
        fsize = (uint64_t)st.st_size;
    }
    if (fsize < 32u) { err = "TRUNCATED"; goto cleanup; }

    uint8_t hdr[32];
    if (read_exact(fp, hdr, sizeof hdr) != 0) { err = "TRUNCATED"; goto cleanup; }

    if (memcmp(hdr, "DFP2", 4) != 0) { err = "BAD_MAGIC"; goto cleanup; }
    if (rd16(hdr + 4) != 2u) { err = "BAD_VERSION"; goto cleanup; }
    if ((rd16(hdr + 6) & (uint16_t)~1u) != 0u) { err = "BAD_FLAGS"; goto cleanup; }

    patch_count = rd32(hdr + 8);
    base_len    = rd32(hdr + 12);
    max_target  = rd32(hdr + 16);
    max_total   = rd32(hdr + 20);

    if (patch_count < 1u || patch_count > MAX_PATCH_COUNT) { err = "BAD_HEADER"; goto cleanup; }
    if (base_len < 1u || base_len > MAX_BASE_LEN) { err = "BAD_HEADER"; goto cleanup; }
    if (max_target < 1u || max_target > MAX_TARGET_LEN) { err = "BAD_HEADER"; goto cleanup; }
    if (max_total < 1u || max_total > MAX_TOTAL_OUT) { err = "BAD_HEADER"; goto cleanup; }
    if (rd32(hdr + 24) != 0u) { err = "BAD_HEADER"; goto cleanup; }
    if (crc32_fast(hdr, 28) != rd32(hdr + 28)) { err = "BAD_CRC"; goto cleanup; }

    /* ---- base image block ------------------------------------------ */
    off = 32u;
    if (off + 12u > fsize) { err = "TRUNCATED"; goto cleanup; }
    uint8_t bh[12];
    if (read_exact(fp, bh, sizeof bh) != 0) { err = "TRUNCATED"; goto cleanup; }
    if (memcmp(bh, "DBAS", 4) != 0) { err = "BAD_BASE_MAGIC"; goto cleanup; }
    if (rd32(bh + 4) != base_len) { err = "BAD_LENGTH"; goto cleanup; }
    if (off + 12u + (uint64_t)base_len > fsize) { err = "TRUNCATED"; goto cleanup; }

    base = (uint8_t *)malloc(base_len);
    if (!base) { err = "IO_ERROR"; goto cleanup; }
    if (read_exact(fp, base, base_len) != 0) { err = "TRUNCATED"; goto cleanup; }
    if (crc32_fast(base, base_len) != rd32(bh + 8)) { err = "BAD_CRC"; goto cleanup; }

    off = 32u + 12u + (uint64_t)base_len;

    /* ---- prescan every patch record header ------------------------- */
    metas = (Meta *)calloc(patch_count, sizeof(Meta));
    if (!metas) { err = "IO_ERROR"; goto cleanup; }

    for (uint32_t i = 0; i < patch_count; i++) {
        if (off + 40u > fsize) { err = "TRUNCATED"; goto cleanup; }
        uint8_t rh[40];
        if (read_exact(fp, rh, sizeof rh) != 0) { err = "TRUNCATED"; goto cleanup; }
        off += 40u;

        if (memcmp(rh, "DPAT", 4) != 0) { err = "BAD_PATCH_MAGIC"; goto cleanup; }

        uint16_t codec = rd16(rh + 4);
        if (codec > 1u) { err = "BAD_CODEC"; goto cleanup; }
        if (codec == 1u && (rd16(hdr + 6) & 1u) == 0u) { err = "BAD_CODEC"; goto cleanup; }
        if (rd16(rh + 6) != 0u) { err = "BAD_PATCH_HEADER"; goto cleanup; }

        uint32_t version_id = rd32(rh + 8);
        if (version_id < 1u || version_id > 1048575u) { err = "BAD_VERSION_ID"; goto cleanup; }
        for (uint32_t j = 0; j < i; j++)
            if (metas[j].version_id == version_id) { err = "DUP_VERSION"; goto cleanup; }

        uint32_t parent_id = rd32(rh + 12);
        int32_t parent_idx = -1;
        if (parent_id != 0u) {
            if (parent_id == version_id) { err = "DEP_CYCLE"; goto cleanup; }
            for (uint32_t j = 0; j < i; j++)
                if (metas[j].version_id == parent_id) { parent_idx = (int32_t)j; break; }
            if (parent_idx < 0) { err = "MISSING_PARENT"; goto cleanup; }
        }

        uint32_t op_count     = rd32(rh + 16);
        uint32_t ops_len      = rd32(rh + 20);
        uint32_t ins_comp_len = rd32(rh + 24);
        uint32_t ins_raw_len  = rd32(rh + 28);
        uint32_t target_len   = rd32(rh + 32);

        if (op_count < 1u || op_count > 65536u) { err = "BAD_LENGTH"; goto cleanup; }
        if (ops_len < 1u || ops_len > 262144u) { err = "BAD_LENGTH"; goto cleanup; }
        if (ins_comp_len > 262144u) { err = "BAD_LENGTH"; goto cleanup; }
        if (ins_raw_len > 262144u) { err = "BAD_LENGTH"; goto cleanup; }
        if (codec == 0u && ins_raw_len != ins_comp_len) { err = "BAD_LENGTH"; goto cleanup; }
        if (ins_comp_len == 0u && ins_raw_len != 0u) { err = "BAD_LENGTH"; goto cleanup; }
        if ((uint64_t)ins_raw_len > (uint64_t)ins_comp_len * 32u) {
            err = "BOMB_LIMIT"; goto cleanup;
        }
        if (target_len < 1u || target_len > max_target) { err = "BAD_LENGTH"; goto cleanup; }

        uint64_t data_off = off;
        uint64_t end = data_off + (uint64_t)ops_len + (uint64_t)ins_comp_len;
        if (end > fsize) { err = "TRUNCATED"; goto cleanup; }
        if (fseeko(fp, (off_t)end, SEEK_SET) != 0) { err = "TRUNCATED"; goto cleanup; }
        off = end;

        metas[i].codec        = codec;
        metas[i].version_id   = version_id;
        metas[i].parent_id    = parent_id;
        metas[i].op_count     = op_count;
        metas[i].ops_len      = ops_len;
        metas[i].ins_comp_len = ins_comp_len;
        metas[i].ins_raw_len  = ins_raw_len;
        metas[i].target_len   = target_len;
        metas[i].target_crc   = rd32(rh + 36);
        metas[i].data_off     = data_off;
        metas[i].parent_idx   = parent_idx;
        metas[i].last_use     = -1;

        if (ops_len > max_ops_len) max_ops_len = ops_len;
        if (ins_comp_len > max_comp_len) max_comp_len = ins_comp_len;
        if (ins_raw_len > max_ins_raw) max_ins_raw = ins_raw_len;

        total_out += target_len;
        if (total_out > (uint64_t)max_total) { err = "EXPAND_LIMIT"; goto cleanup; }
    }

    if (off != fsize) { err = "TRAILING_DATA"; goto cleanup; }

    /* ---- retention plan: last patch index using each version ------- */
    for (uint32_t i = 0; i < patch_count; i++) {
        metas[i].last_use = -1;
        if (metas[i].parent_idx >= 0)
            metas[metas[i].parent_idx].last_use = (int32_t)i;
    }

    /* Deterministic residency check: a version stays live from the step
     * that produced it until the step that last consumes it.  Reject up
     * front when more than MAX_LIVE_VERSIONS would ever be resident. */
    {
        int32_t live = 0;
        for (uint32_t i = 0; i < patch_count; i++) {
            /* release versions whose last use is this step */
            for (uint32_t j = 0; j < i; j++)
                if (metas[j].last_use == (int32_t)i) live--;
            if (metas[i].last_use > (int32_t)i) {
                live++;
                if (live > (int32_t)MAX_LIVE_VERSIONS) { err = "VERSION_LIMIT"; goto cleanup; }
            }
        }
    }

    /* ---- reusable stream buffers sized to the archive maxima ------- */
    if (max_ops_len) {
        ops_buf = (uint8_t *)malloc(max_ops_len);
        if (!ops_buf) { err = "IO_ERROR"; goto cleanup; }
    }
    if (max_comp_len) {
        comp_buf = (uint8_t *)malloc(max_comp_len);
        if (!comp_buf) { err = "IO_ERROR"; goto cleanup; }
    }
    if (max_ins_raw) {
        ins_buf = (uint8_t *)malloc(max_ins_raw);
        if (!ins_buf) { err = "IO_ERROR"; goto cleanup; }
    }
    images = (uint8_t **)calloc(patch_count, sizeof(uint8_t *));
    if (!images) { err = "IO_ERROR"; goto cleanup; }
    g_pool_cap = max_target;

    /* ---- apply ------------------------------------------------------ */
    for (uint32_t i = 0; i < patch_count; i++) {
        Meta *m = &metas[i];
        if (fseeko(fp, (off_t)m->data_off, SEEK_SET) != 0) { err = "TRUNCATED"; goto cleanup; }
        if (read_exact(fp, ops_buf, m->ops_len) != 0) { err = "TRUNCATED"; goto cleanup; }
        if (m->ins_comp_len &&
            read_exact(fp, comp_buf, m->ins_comp_len) != 0) { err = "TRUNCATED"; goto cleanup; }

        if (m->codec == 1u) {
            if (lz77_expand(comp_buf, m->ins_comp_len, ins_buf, m->ins_raw_len) != 0) {
                err = "BAD_LZ"; goto cleanup;
            }
        } else if (m->ins_raw_len) {
            memcpy(ins_buf, comp_buf, m->ins_comp_len);
        }

        const uint8_t *parent;
        size_t parent_len;
        if (m->parent_idx < 0) {
            parent = base;
            parent_len = base_len;
        } else {
            if (!images[m->parent_idx]) { err = "MISSING_PARENT"; goto cleanup; }
            parent = images[m->parent_idx];
            parent_len = metas[m->parent_idx].target_len;
        }

        uint8_t *target = pool_get();
        if (!target) { err = "IO_ERROR"; goto cleanup; }

        const char *e = exec_ops(ops_buf, m->ops_len, m->op_count,
                                 parent, parent_len, ins_buf, m->ins_raw_len,
                                 target, m->target_len);
        if (e) { pool_put(target); err = e; goto cleanup; }

        if (crc32_fast(target, m->target_len) != m->target_crc) {
            pool_put(target); err = "BAD_CRC"; goto cleanup;
        }

        digest = fnv_upd(digest, target, m->target_len);
        ops_done += m->op_count;

        /* Release historical images whose last use was this patch. */
        for (uint32_t j = 0; j < i; j++) {
            if (metas[j].last_use == (int32_t)i && images[j]) {
                pool_put(images[j]);
                images[j] = NULL;
                alive--;
            }
        }
        /* Retain the freshly produced image only if a later patch needs it. */
        if (m->last_use > (int32_t)i) {
            images[i] = target;
            alive++;
            if ((uint32_t)alive > MAX_LIVE_VERSIONS) { err = "VERSION_LIMIT"; goto cleanup; }
        } else {
            pool_put(target);
        }
    }

cleanup:
    if (images) {
        for (uint32_t i = 0; i < patch_count; i++)
            if (images[i]) pool_put(images[i]);
        free(images);
    }
    pool_reset();
    free(ops_buf);
    free(comp_buf);
    free(ins_buf);
    free(base);
    free(metas);
    if (fp) fclose(fp);

    if (err) {
        if (!silent) printf("{\"ok\":false,\"error\":\"%s\"}\n", err);
        return 1;
    }
    if (out_bytes) *out_bytes = total_out;
    if (!silent) {
        printf("{\"ok\":true,\"patches\":%u,\"ops\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               patch_count, (unsigned long long)ops_done,
               (unsigned long long)total_out, (unsigned long long)digest);
    }
    return 0;
}
