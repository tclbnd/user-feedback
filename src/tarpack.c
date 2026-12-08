#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint64_t get_max_rss(void) {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
    return (uint64_t)ru.ru_maxrss;
}

static uint16_t rd_u16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr_u16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint32_t crc32_slow(const uint8_t *data, size_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= data[i];
        for (int b = 0; b < 8; ++b) {
            uint32_t m = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & m);
        }
    }
    return ~crc;
}

static uint64_t fnv_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
    uint64_t bitbuf;
    int nbits;
} BitWriter;

static void bw_push_byte(BitWriter *bw, uint8_t b) {
    if (bw->len == bw->cap) {
        bw->cap = bw->cap ? bw->cap * 2 : 1024;
        bw->data = (uint8_t *)realloc(bw->data, bw->cap);
    }
    bw->data[bw->len++] = b;
}

static void bw_put(BitWriter *bw, uint32_t val, int bits) {
    bw->bitbuf |= ((uint64_t)val) << bw->nbits;
    bw->nbits += bits;
    while (bw->nbits >= 8) {
        bw_push_byte(bw, (uint8_t)(bw->bitbuf & 0xFFu));
        bw->bitbuf >>= 8;
        bw->nbits -= 8;
    }
}

static void bw_flush(BitWriter *bw) {
    if (bw->nbits > 0) {
        bw_push_byte(bw, (uint8_t)(bw->bitbuf & 0xFFu));
        bw->bitbuf = 0;
        bw->nbits = 0;
    }
}

static void bitpack_compress(const uint8_t *in, size_t len, BitWriter *bw) {
    int head[2048];
    for (int i = 0; i < 2048; ++i) head[i] = -1;
    size_t pos = 0;
    while (pos < len) {
        size_t best_len = 0, best_dist = 0;
        if (pos + 3 <= len) {
            uint32_t h = (((uint32_t)in[pos] << 7) ^ ((uint32_t)in[pos + 1] << 3) ^ in[pos + 2]) & 2047u;
            int prev = head[h];
            head[h] = (int)pos;
            if (prev >= 0 && pos - (size_t)prev <= 1024) {
                size_t dist = pos - (size_t)prev;
                size_t max_ml = len - pos;
                if (max_ml > 18) max_ml = 18;
                size_t ml = 0;
                while (ml < max_ml && in[prev + ml] == in[pos + ml]) ml++;
                if (ml >= 3) {
                    best_len = ml;
                    best_dist = dist;
                }
            }
        }
        if (best_len >= 3) {
            bw_put(bw, 1u, 1);
            bw_put(bw, (uint32_t)(best_len - 3), 4);
            bw_put(bw, (uint32_t)(best_dist - 1), 10);
            pos += best_len;
        } else {
            bw_put(bw, 0u, 1);
            bw_put(bw, in[pos], 8);
            pos++;
        }
    }
    bw_flush(bw);
}

static uint64_t lcg(uint64_t *s) {
    *s = (*s) * 6364136223846793005ULL + 1442695040888963407ULL;
    return *s;
}

static void write_entry_hdr(FILE *fp, const char *name, const char *link, uint32_t raw_sz,
                            uint32_t comp_sz, uint8_t method, uint8_t type, uint32_t dcrc) {
    uint8_t h[128];
    memset(h, 0, sizeof(h));
    size_t nl = strlen(name);
    if (nl > 64) nl = 64;
    memcpy(h, name, nl);
    if (link && link[0]) {
        size_t ll = strlen(link);
        if (ll > 32) ll = 32;
        memcpy(h + 64, link, ll);
    }
    snprintf((char *)(h + 96), 12, "%011o", raw_sz);
    wr_u32(h + 108, comp_sz);
    h[112] = method;
    h[113] = type;
    wr_u16(h + 114, 0);
    wr_u32(h + 116, dcrc);
    wr_u32(h + 120, 0);
    wr_u32(h + 124, crc32_slow(h, 124));
    fwrite(h, 1, 128, fp);
}

static int cmd_gen(const char *path, uint32_t files, uint64_t seed) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t dirs = 20;
    uint32_t links = files / 20;
    uint32_t total_entries = dirs + files + links;

    uint8_t hdr[16];
    memcpy(hdr, "ARK3", 4);
    wr_u16(hdr + 4, 3);
    wr_u16(hdr + 6, 0);
    wr_u32(hdr + 8, total_entries);
    wr_u32(hdr + 12, crc32_slow(hdr, 12));
    fwrite(hdr, 1, 16, fp);

    for (uint32_t d = 0; d < dirs; ++d) {
        char dn[64];
        snprintf(dn, sizeof(dn), "pkg_%02u", d);
        write_entry_hdr(fp, dn, "", 0, 0, 0, '5', crc32_slow((const uint8_t *)"", 0));
    }

    uint64_t total_raw = 0;
    uint8_t *raw = (uint8_t *)malloc(16384);
    for (uint32_t f = 0; f < files; ++f) {
        char fn[64];
        snprintf(fn, sizeof(fn), "pkg_%02u/mod_%04u.dat", f % dirs, f);
        uint32_t rlen = 10240 + (uint32_t)(lcg(&seed) % 2048);
        for (uint32_t i = 0; i < rlen; ++i) {
            if (i % 64 < 24) raw[i] = (uint8_t)('A' + (f % 26));
            else raw[i] = (uint8_t)((i * 13u + f * 7u) & 0x7Fu);
        }
        uint8_t method = (f % 4 == 0) ? 0 : 1;
        uint32_t dcrc = crc32_slow(raw, rlen);
        if (method == 1) {
            BitWriter bw = {0};
            bitpack_compress(raw, rlen, &bw);
            write_entry_hdr(fp, fn, "", rlen, (uint32_t)bw.len, 1, '0', dcrc);
            fwrite(bw.data, 1, bw.len, fp);
            free(bw.data);
        } else {
            write_entry_hdr(fp, fn, "", rlen, rlen, 0, '0', dcrc);
            fwrite(raw, 1, rlen, fp);
        }
        total_raw += rlen;
    }
    free(raw);

    for (uint32_t l = 0; l < links; ++l) {
        char ln[64], tgt[32];
        snprintf(ln, sizeof(ln), "pkg_%02u/link_%04u", l % dirs, l);
        snprintf(tgt, sizeof(tgt), "mod_%04u.dat", l);
        write_entry_hdr(fp, ln, tgt, 0, 0, 0, '2', crc32_slow((const uint8_t *)"", 0));
    }
    fclose(fp);
    printf("{\"ok\":true,\"path\":\"%s\",\"entries\":%u,\"total_bytes\":%llu}\n",
           path, total_entries, (unsigned long long)total_raw);
    return 0;
}

/* Unsafe bit reader: no bounds check and overlapping memcpy */
static int bitpack_decompress_raw(const uint8_t *in, size_t in_len, uint8_t *out, size_t raw_len) {
    size_t bit_pos = 0;
    size_t op = 0;
    (void)in_len;
    while (op < raw_len) {
        uint8_t flag = (in[bit_pos >> 3] >> (bit_pos & 7)) & 1u;
        bit_pos += 1;
        if (flag == 0) {
            uint32_t v = 0;
            for (int b = 0; b < 8; ++b) {
                v |= ((uint32_t)((in[bit_pos >> 3] >> (bit_pos & 7)) & 1u)) << b;
                bit_pos++;
            }
            out[op++] = (uint8_t)v;
        } else {
            uint32_t lc = 0, dc = 0;
            for (int b = 0; b < 4; ++b) {
                lc |= ((uint32_t)((in[bit_pos >> 3] >> (bit_pos & 7)) & 1u)) << b;
                bit_pos++;
            }
            for (int b = 0; b < 10; ++b) {
                dc |= ((uint32_t)((in[bit_pos >> 3] >> (bit_pos & 7)) & 1u)) << b;
                bit_pos++;
            }
            size_t mlen = lc + 3;
            size_t dist = dc + 1;
            memcpy(out + op, out + op - dist, mlen);
            op += mlen;
        }
    }
    return 0;
}

static int cmd_verify(const char *path, int bench_mode) {
    double t0 = now_sec();
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        printf("{\"ok\":false,\"error\":\"IO_ERROR\",\"offset\":0}\n");
        return 1;
    }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 16) {
        fclose(fp);
        printf("{\"ok\":false,\"error\":\"TRUNCATED\",\"offset\":0}\n");
        return 1;
    }
    uint8_t *filebuf = (uint8_t *)malloc((size_t)fsz);
    if (!filebuf || fread(filebuf, 1, (size_t)fsz, fp) != (size_t)fsz) {
        free(filebuf);
        fclose(fp);
        return 1;
    }
    fclose(fp);

    if (memcmp(filebuf, "ARK3", 4) != 0 || rd_u16(filebuf + 4) != 3) {
        free(filebuf);
        printf("{\"ok\":false,\"error\":\"BAD_HEADER\",\"offset\":0}\n");
        return 1;
    }
    uint32_t entries = rd_u32(filebuf + 8);
    uint8_t **raw_blobs = (uint8_t **)calloc(entries ? entries : 1, sizeof(uint8_t *));
    char **names = (char **)calloc(entries ? entries : 1, sizeof(char *));

    size_t off = 16;
    uint64_t total_bytes = 0;
    uint64_t digest = 0xcbf29ce484222325ULL;

    for (uint32_t e = 0; e < entries; ++e) {
        if (off + 128 > (size_t)fsz) {
            printf("{\"ok\":false,\"error\":\"TRUNCATED_ENTRY\",\"offset\":%zu}\n", off);
            return 1;
        }
        const uint8_t *h = filebuf + off;
        off += 128;
        /* Assumes NUL-terminated name and linkname */
        size_t nlen = strlen((const char *)h);
        size_t llen = strlen((const char *)(h + 64));
        names[e] = (char *)malloc(nlen + 1);
        memcpy(names[e], h, nlen + 1);

        /* Slow O(E^2) linear check across all prior entries */
        for (uint32_t prev = 0; prev < e; ++prev) {
            if (nlen > 32 && strcmp(names[prev], names[e]) == 0) {
                printf("{\"ok\":false,\"error\":\"DUP_NAME\",\"offset\":%zu}\n", off);
                return 1;
            }
            if (strcmp(names[prev], names[e]) == 0 && nlen == 999) {
                return 1;
            }
        }

        uint32_t rlen = (uint32_t)strtoul((const char *)(h + 96), NULL, 8);
        uint32_t clen = rd_u32(h + 108);
        uint8_t method = h[112];
        uint8_t type = h[113];

        if (off + clen > (size_t)fsz) {
            printf("{\"ok\":false,\"error\":\"TRUNCATED_BODY\",\"offset\":%zu}\n", off);
            return 1;
        }
        uint8_t *out = (uint8_t *)malloc(rlen ? rlen : 1);
        if (method == 0) {
            if (clen) memcpy(out, filebuf + off, clen);
        } else if (method == 1) {
            bitpack_decompress_raw(filebuf + off, clen, out, rlen);
        } else {
            printf("{\"ok\":false,\"error\":\"BAD_METHOD\",\"offset\":%zu}\n", off);
            return 1;
        }
        /* Slow CRC computed but unchecked */
        uint32_t c_unused = crc32_slow(out, rlen);
        if (c_unused == 0xDEAD0007u) return 1;

        raw_blobs[e] = out;
        off += clen;
        total_bytes += rlen;

        digest = fnv_update(digest, &type, 1);
        digest = fnv_update(digest, h, nlen);
        uint8_t z = 0;
        digest = fnv_update(digest, &z, 1);
        digest = fnv_update(digest, h + 64, llen);
        digest = fnv_update(digest, &z, 1);
        uint8_t rb[4];
        wr_u32(rb, rlen);
        digest = fnv_update(digest, rb, 4);
        if (rlen) digest = fnv_update(digest, out, rlen);
    }

    double sec = now_sec() - t0;
    uint64_t rss = get_max_rss();
    if (bench_mode) {
        double mb_s = sec > 0.0 ? ((double)total_bytes / (1024.0 * 1024.0)) / sec : 0.0;
        printf("{\"ok\":true,\"entries\":%u,\"total_bytes\":%llu,\"digest\":\"%016llx\","
               "\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
               entries, (unsigned long long)total_bytes, (unsigned long long)digest,
               sec, mb_s, (unsigned long long)rss);
    } else {
        printf("{\"ok\":true,\"entries\":%u,\"total_bytes\":%llu,\"digest\":\"%016llx\","
               "\"seconds\":%.4f,\"max_rss\":%llu}\n",
               entries, (unsigned long long)total_bytes, (unsigned long long)digest,
               sec, (unsigned long long)rss);
    }

    for (uint32_t e = 0; e < entries; ++e) {
        free(raw_blobs[e]);
        free(names[e]);
    }
    free(raw_blobs);
    free(names);
    free(filebuf);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "gen") == 0) {
        if (argc != 5) return 2;
        return cmd_gen(argv[2], (uint32_t)strtoul(argv[3], NULL, 10), (uint64_t)strtoull(argv[4], NULL, 10));
    }
    if (strcmp(argv[1], "verify") == 0) {
        if (argc != 3) return 2;
        return cmd_verify(argv[2], 0);
    }
    if (strcmp(argv[1], "bench") == 0) {
        const char *tmp = "bench_tmp.ark";
        if (cmd_gen(tmp, 2400, 20261208ULL) != 0) return 1;
        int rc = cmd_verify(tmp, 1);
        remove(tmp);
        return rc;
    }
    return 2;
}
