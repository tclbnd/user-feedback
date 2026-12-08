#if defined(__APPLE__)
#define _DARWIN_C_SOURCE 1
#endif
#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/resource.h>
#include <time.h>

#define WPK_MAX_SEGMENTS 2048u
#define WPK_MAX_LEN      (1u << 20)   /* comp_len / uncomp_len upper bound */
#define WPK_MAX_RECORDS  8192u
#define WPK_MAX_KEY      128u
#define WPK_MAX_VALUE    4096u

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

/* IEEE CRC32 (reflected, polynomial 0xEDB88320), table driven. */
static uint32_t crc_table[256];
static int crc_table_ready = 0;

static void crc32_init(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc_table[i] = c;
    }
    crc_table_ready = 1;
}

static uint32_t crc32_calc(const uint8_t *data, size_t len) {
    if (!crc_table_ready) crc32_init();
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++)
        crc = crc_table[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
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

/* Strict UTF-8 for keys: rejects NUL bytes, overlong encodings, UTF-16
 * surrogates and code points above U+10FFFF. */
static int utf8_key_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t b = s[i];
        if (b == 0) return 0;
        if (b < 0x80) { i++; continue; }

        size_t need;
        uint8_t lo = 0x80, hi = 0xBF;
        if (b >= 0xC2 && b <= 0xDF) {
            need = 1;
        } else if (b == 0xE0) {
            need = 2; lo = 0xA0;          /* exclude overlong 3-byte forms */
        } else if (b >= 0xE1 && b <= 0xEC) {
            need = 2;
        } else if (b == 0xED) {
            need = 2; hi = 0x9F;          /* exclude UTF-16 surrogates */
        } else if (b >= 0xEE && b <= 0xEF) {
            need = 2;
        } else if (b == 0xF0) {
            need = 3; lo = 0x90;          /* exclude overlong 4-byte forms */
        } else if (b >= 0xF1 && b <= 0xF3) {
            need = 3;
        } else if (b == 0xF4) {
            need = 3; hi = 0x8F;          /* exclude > U+10FFFF */
        } else {
            return 0;
        }

        if (n - i - 1 < need) return 0;
        if (s[i + 1] < lo || s[i + 1] > hi) return 0;
        for (size_t j = 2; j <= need; j++)
            if (s[i + j] < 0x80 || s[i + j] > 0xBF) return 0;
        i += need + 1;
    }
    return 1;
}

static int emit_error(const char *code, int silent) {
    if (!silent) printf("{\"ok\":false,\"error\":\"%s\"}\n", code);
    return 1;
}

/* Validate the decompressed record stream of one segment, updating the
 * running digest and totals.  Returns an error code or NULL on success. */
static const char *parse_records(const uint8_t *buf, size_t len, uint32_t rec_count,
                                 uint64_t first_lsn, uint64_t index_last_lsn,
                                 uint64_t *digest, uint64_t *total_bytes,
                                 uint64_t *total_recs, uint64_t *out_last_lsn) {
    size_t off = 0;
    uint64_t cur_lsn = first_lsn;

    for (uint32_t r = 0; r < rec_count; r++) {
        if (len - off < 8) return "TRAILING_RECORD";
        uint32_t delta = rd32(buf + off);
        uint8_t op = buf[off + 4];
        uint8_t kl = buf[off + 5];
        uint16_t vl = rd16(buf + off + 6);
        off += 8;

        if (r == 0) {
            if (delta != 0) return "BAD_LSN";
        } else if (delta < 1) {
            return "BAD_LSN";           /* LSN must not go backwards or repeat */
        }
        cur_lsn += delta;

        if (op < 1 || op > 3) return "BAD_OP";
        if (kl < 1 || kl > WPK_MAX_KEY) return "BAD_RECORD";
        if (op == 1) {
            if (vl < 1 || vl > WPK_MAX_VALUE) return "BAD_RECORD";
        } else if (op == 2) {
            if (vl != 0) return "BAD_RECORD";
        } else {
            if (vl != 8) return "BAD_RECORD";
        }

        if ((size_t)kl + (size_t)vl > len - off) return "TRAILING_RECORD";
        if (!utf8_key_valid(buf + off, kl)) return "BAD_UTF8";

        *digest = fnv_rec(*digest, cur_lsn, op, buf + off, kl, buf + off + kl, vl);
        off += (size_t)kl + (size_t)vl;
        *total_bytes += (uint64_t)kl + (uint64_t)vl;
        (*total_recs)++;
    }

    if (off != len) return "TRAILING_RECORD";
    if (cur_lsn != index_last_lsn) return "BAD_LSN";
    *out_last_lsn = cur_lsn;
    return NULL;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = NULL;
    uint8_t *index_buf = NULL;
    uint8_t *in_buf = NULL;
    uint8_t *out_buf = NULL;
    const char *err = NULL;

    uint64_t seg_count = 0, index_offset = 0;
    uint64_t total_recs = 0, total_bytes = 0, last_lsn = 0;
    uint64_t digest = 14695981039346656037ULL;
    int success = 0;

    fp = fopen(path, "rb");
    if (!fp) { err = "IO_ERROR"; goto done; }

    if (fseeko(fp, 0, SEEK_END) != 0) { err = "IO_ERROR"; goto done; }
    off_t end = ftello(fp);
    if (end < 0) { err = "IO_ERROR"; goto done; }
    uint64_t file_size = (uint64_t)end;
    if (file_size < 32) { err = "TRUNCATED"; goto done; }
    if (fseeko(fp, 0, SEEK_SET) != 0) { err = "IO_ERROR"; goto done; }

    uint8_t hdr[32];
    if (fread(hdr, 1, sizeof hdr, fp) != sizeof hdr) { err = "TRUNCATED"; goto done; }

    /* ---- file header, fields validated in specification order ---- */
    if (memcmp(hdr, "WPK4", 4) != 0) { err = "BAD_MAGIC"; goto done; }
    uint16_t version = rd16(hdr + 4);
    if (version != 4) { err = "BAD_VERSION"; goto done; }
    uint16_t flags = rd16(hdr + 6);
    if ((flags & 0xFFFEu) != 0) { err = "BAD_FLAGS"; goto done; }
    uint32_t sc = rd32(hdr + 8);
    if (sc < 1 || sc > WPK_MAX_SEGMENTS) { err = "BAD_HEADER"; goto done; }
    seg_count = sc;
    index_offset = rd64(hdr + 12);
    if (index_offset < 32 || index_offset >= file_size) { err = "BAD_INDEX"; goto done; }
    uint32_t il = rd32(hdr + 20);
    if ((uint64_t)seg_count * 32ULL != (uint64_t)il) { err = "BAD_INDEX"; goto done; }
    uint32_t hdr_reserved = rd32(hdr + 24);
    if (hdr_reserved != 0) { err = "BAD_HEADER"; goto done; }
    uint32_t hdr_crc = rd32(hdr + 28);
    if (crc32_calc(hdr, 28) != hdr_crc) { err = "BAD_CRC"; goto done; }

    uint64_t index_len = (uint64_t)il;
    uint64_t index_end = index_offset + index_len;
    if (index_end < file_size) { err = "TRAILING_DATA"; goto done; }
    if (index_end > file_size) { err = "TRUNCATED"; goto done; }

    /* ---- trailing segment index ---- */
    index_buf = (uint8_t *)malloc((size_t)index_len);
    if (!index_buf) { err = "IO_ERROR"; goto done; }
    if (fseeko(fp, (off_t)index_offset, SEEK_SET) != 0) { err = "IO_ERROR"; goto done; }
    if (fread(index_buf, 1, (size_t)index_len, fp) != (size_t)index_len) {
        err = "TRUNCATED"; goto done;
    }

    /* ---- cross-validate index, physical tiling, lengths and codecs ---- */
    uint64_t expected_off = 32;
    uint64_t prev_last_lsn = 0;
    int have_prev = 0;
    uint32_t max_comp = 0, max_uncomp = 0;
    int has_lz = 0;

    for (uint32_t s = 0; s < seg_count; s++) {
        const uint8_t *ie = index_buf + (size_t)s * 32u;
        uint64_t first_lsn = rd64(ie);
        uint64_t last_lsn_i = rd64(ie + 8);
        uint32_t seg_off = rd32(ie + 16);
        uint32_t comp_len = rd32(ie + 20);
        uint32_t uncomp_len = rd32(ie + 24);
        uint16_t codec = rd16(ie + 28);
        uint16_t rec_count = rd16(ie + 30);

        if (first_lsn < 1 || first_lsn > last_lsn_i) { err = "BAD_LSN"; goto done; }
        if (have_prev && first_lsn <= prev_last_lsn) { err = "BAD_LSN"; goto done; }

        if (comp_len < 1 || comp_len > WPK_MAX_LEN ||
            uncomp_len < 1 || uncomp_len > WPK_MAX_LEN) {
            err = "BAD_LENGTH"; goto done;
        }
        if (codec == 0 && comp_len != uncomp_len) { err = "BAD_LENGTH"; goto done; }
        if ((uint64_t)uncomp_len > (uint64_t)comp_len * 32ULL) { err = "BOMB_LIMIT"; goto done; }
        if (codec != 0 && codec != 1) { err = "BAD_CODEC"; goto done; }
        if (codec == 1 && (flags & 1u) == 0) { err = "BAD_CODEC"; goto done; }
        if (rec_count < 1 || rec_count > WPK_MAX_RECORDS) { err = "BAD_INDEX"; goto done; }

        /* [seg_off, seg_off + 20 + comp_len) must tile [32, index_offset). */
        if ((uint64_t)seg_off != expected_off) { err = "BAD_OFFSET"; goto done; }
        expected_off += 20ULL + (uint64_t)comp_len;
        if (expected_off > index_offset) { err = "BAD_OFFSET"; goto done; }

        prev_last_lsn = last_lsn_i;
        have_prev = 1;
        if (comp_len > max_comp) max_comp = comp_len;
        if (uncomp_len > max_uncomp) max_uncomp = uncomp_len;
        if (codec == 1) has_lz = 1;
    }
    if (expected_off != index_offset) { err = "BAD_OFFSET"; goto done; }

    /* ---- reusable per-segment stream buffers (never the whole archive) ---- */
    out_buf = (uint8_t *)malloc((size_t)max_uncomp);
    if (!out_buf) { err = "IO_ERROR"; goto done; }
    if (has_lz) {
        in_buf = (uint8_t *)malloc((size_t)max_comp);
        if (!in_buf) { err = "IO_ERROR"; goto done; }
    }

    if (fseeko(fp, 32, SEEK_SET) != 0) { err = "IO_ERROR"; goto done; }

    /* ---- stream each segment exactly once ---- */
    for (uint32_t s = 0; s < seg_count; s++) {
        const uint8_t *ie = index_buf + (size_t)s * 32u;
        uint64_t first_lsn = rd64(ie);
        uint64_t last_lsn_i = rd64(ie + 8);
        uint32_t comp_len = rd32(ie + 20);
        uint32_t uncomp_len = rd32(ie + 24);
        uint16_t codec = rd16(ie + 28);
        uint16_t rec_count = rd16(ie + 30);

        uint8_t seg_hdr[20];
        if (fread(seg_hdr, 1, sizeof seg_hdr, fp) != sizeof seg_hdr) {
            err = "TRUNCATED"; goto done;
        }
        if (memcmp(seg_hdr, "SGMT", 4) != 0) { err = "BAD_SEG_MAGIC"; goto done; }
        uint32_t seg_id = rd32(seg_hdr + 4);
        uint32_t seg_reserved = rd32(seg_hdr + 8);
        if (seg_id != s || seg_reserved != 0) { err = "BAD_SEG_HEADER"; goto done; }
        uint32_t seg_uncomp = rd32(seg_hdr + 12);
        if (seg_uncomp != uncomp_len) { err = "INDEX_MISMATCH"; goto done; }
        uint32_t payload_crc = rd32(seg_hdr + 16);

        const uint8_t *decoded;
        if (codec == 0) {
            if (fread(out_buf, 1, (size_t)comp_len, fp) != (size_t)comp_len) {
                err = "TRUNCATED"; goto done;
            }
            decoded = out_buf;
        } else {
            if (fread(in_buf, 1, (size_t)comp_len, fp) != (size_t)comp_len) {
                err = "TRUNCATED"; goto done;
            }

            /* LZ77: control bytes consumed LSB-first; bit 0 = literal byte,
             * bit 1 = uint16 token -> dist = (token >> 4) + 1, len = (token & 0xF) + 3. */
            size_t ip = 0, op = 0;
            uint8_t ctrl = 0;
            unsigned ctrl_bits = 0;
            int bad_lz = 0;

            while (op < (size_t)uncomp_len) {
                if (ctrl_bits == 0) {
                    if (ip >= (size_t)comp_len) { bad_lz = 1; break; }
                    ctrl = in_buf[ip++];
                    ctrl_bits = 8;
                }
                unsigned bit = ctrl & 1u;
                ctrl >>= 1;
                ctrl_bits--;

                if (bit == 0) {
                    if (ip >= (size_t)comp_len) { bad_lz = 1; break; }
                    out_buf[op++] = in_buf[ip++];
                } else {
                    if ((size_t)comp_len - ip < 2) { bad_lz = 1; break; }
                    uint16_t token = (uint16_t)in_buf[ip] | ((uint16_t)in_buf[ip + 1] << 8);
                    ip += 2;
                    size_t dist = (size_t)(token >> 4) + 1;     /* 1..4096 */
                    size_t mlen = (size_t)(token & 0x0Fu) + 3;  /* 3..18 */
                    if (dist > op) { bad_lz = 1; break; }       /* reference before output */
                    if ((size_t)uncomp_len - op < mlen) { bad_lz = 1; break; }
                    for (size_t i = 0; i < mlen; i++)
                        out_buf[op + i] = out_buf[op + i - dist];
                    op += mlen;
                }
            }

            if (bad_lz || op != (size_t)uncomp_len || ip != (size_t)comp_len) {
                err = "BAD_LZ"; goto done;
            }
            decoded = out_buf;
        }

        if (crc32_calc(decoded, (size_t)uncomp_len) != payload_crc) {
            err = "BAD_CRC"; goto done;
        }

        const char *rec_err = parse_records(decoded, (size_t)uncomp_len, rec_count,
                                            first_lsn, last_lsn_i, &digest,
                                            &total_bytes, &total_recs, &last_lsn);
        if (rec_err) { err = rec_err; goto done; }
    }

    success = 1;

done:
    free(index_buf);
    free(in_buf);
    free(out_buf);
    if (fp) fclose(fp);

    if (!success) return emit_error(err ? err : "IO_ERROR", silent);

    if (out_bytes) *out_bytes = total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"segments\":%llu,\"records\":%llu,\"total_bytes\":%llu,"
               "\"last_lsn\":%llu,\"digest\":\"%016llx\"}\n",
               (unsigned long long)seg_count, (unsigned long long)total_recs,
               (unsigned long long)total_bytes, (unsigned long long)last_lsn,
               (unsigned long long)digest);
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
    wr32(hdr + 28, crc32_calc(hdr, 28));
    fwrite(hdr, 1, 32, fp);

    uint8_t *pay = (uint8_t *)malloc(seg_pay);
    for (uint32_t r = 0; r < recs_per_seg; r++) {
        uint8_t *p = pay + r * rec_len;
        wr32(p, r == 0 ? 0 : 1);
        p[4] = 1; p[5] = kl; wr16(p + 6, vl);
        memset(p + 8, 'k', kl);
        memset(p + 8 + kl, (uint8_t)(r & 0xFF), vl);
    }
    uint32_t pcrc = crc32_calc(pay, seg_pay);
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
    uint64_t peak_rss = 0;
#if defined(__linux__)
    {
        FILE *st = fopen("/proc/self/status", "r");
        if (st) {
            char line[256];
            while (fgets(line, sizeof line, st)) {
                if (strncmp(line, "VmHWM:", 6) == 0) {
                    unsigned long long kb = 0;
                    if (sscanf(line + 6, "%llu", &kb) == 1) peak_rss = kb * 1024ULL;
                    break;
                }
            }
            fclose(st);
        }
    }
#else
    {
        struct rusage ru;
        if (getrusage(RUSAGE_SELF, &ru) == 0)
            peak_rss = (uint64_t)ru.ru_maxrss;   /* bytes on macOS */
    }
#endif
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f,"
           "\"peak_rss_bytes\":%llu}\n",
           (unsigned long long)total_bytes, sec, mb_s,
           (unsigned long long)peak_rss);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) return decode_file(argv[2], 0, NULL);
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: walpack <decode file|bench>\n");
    return 2;
}
