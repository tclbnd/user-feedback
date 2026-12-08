#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

/* ============================== constants ============================== */

static const uint8_t HEAD_MAGIC[8] = { 'I', 'D', 'X', '3', 0x00, 0x01, '\r', '\n' };
static const uint8_t FOOT_MAGIC[4] = { '3', 'X', 'D', 'I' };

#define MAX_BLOCK_COUNT   65536u
#define MAX_BLOCK_UNCOMP  (16u << 20)   /* 16 MiB per block */
#define MAX_TOTAL_UNCOMP  (64u << 20)   /* 64 MiB overall */
#define MAX_BLOOM_LEN     (1u << 20)    /* 1 MiB */
#define MAX_KEY_LEN       65536u
#define DESC_SIZE         28u
#define FOOTER_SIZE       40u
#define HEADER_SIZE       8u
#define FNV_OFFSET_BASIS  14695981039346656037ULL

typedef enum {
    ERR_OK = 0,
    ERR_IO,
    ERR_BAD_MAGIC,
    ERR_TRUNCATED,
    ERR_BAD_FOOTER,
    ERR_BAD_BLOOM,
    ERR_BAD_CRC,
    ERR_BAD_BLOCK,
    ERR_BAD_OFFSET,
    ERR_BAD_COUNT,
    ERR_BOMB_LIMIT,
    ERR_BAD_COMPRESS,
    ERR_BAD_VARINT,
    ERR_BAD_PREFIX,
    ERR_BAD_KEY,
    ERR_BAD_ORDER,
    ERR_TRAILING
} ErrCode;

static const char *err_name(ErrCode e) {
    switch (e) {
        case ERR_IO:            return "IO_ERROR";
        case ERR_BAD_MAGIC:     return "BAD_MAGIC";
        case ERR_TRUNCATED:     return "TRUNCATED";
        case ERR_BAD_FOOTER:    return "BAD_FOOTER";
        case ERR_BAD_BLOOM:     return "BAD_BLOOM";
        case ERR_BAD_CRC:       return "BAD_CRC";
        case ERR_BAD_BLOCK:     return "BAD_BLOCK";
        case ERR_BAD_OFFSET:    return "BAD_OFFSET";
        case ERR_BAD_COUNT:     return "BAD_COUNT";
        case ERR_BOMB_LIMIT:    return "BOMB_LIMIT";
        case ERR_BAD_COMPRESS:  return "BAD_COMPRESS";
        case ERR_BAD_VARINT:    return "BAD_VARINT";
        case ERR_BAD_PREFIX:    return "BAD_PREFIX";
        case ERR_BAD_KEY:       return "BAD_KEY";
        case ERR_BAD_ORDER:     return "BAD_ORDER";
        case ERR_TRAILING:      return "TRAILING_BYTES";
        default:                return "INTERNAL";
    }
}

/* ============================== primitives ============================== */

static uint32_t crc32_tbl[256];
static int crc_ready = 0;
static void crc_init(void) {
    if (crc_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc32_tbl[i] = c;
    }
    crc_ready = 1;
}
static uint32_t crc32_calc(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++)
        c = crc32_tbl[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

static uint16_t rd_le16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t rd_le64(const uint8_t *p) {
    return (uint64_t)rd_le32(p) | ((uint64_t)rd_le32(p + 4) << 32);
}
static void wr_le16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void wr_le64(uint8_t *p, uint64_t v) {
    wr_le32(p, (uint32_t)v);
    wr_le32(p + 4, (uint32_t)(v >> 32));
}

static uint64_t fnv1a_step(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

/* Growable byte buffer with overflow-checked growth. */
typedef struct { uint8_t *d; size_t len, cap; } Buf;

static int buf_reserve(Buf *b, size_t extra) {
    if (extra > SIZE_MAX - b->len) return 0;
    size_t need = b->len + extra;
    if (need <= b->cap) return 1;
    size_t nc = b->cap ? b->cap : 4096;
    while (nc < need) {
        if (nc > SIZE_MAX / 2) { nc = need; break; }
        nc *= 2;
    }
    if (nc < need) return 0;
    uint8_t *np = (uint8_t *)realloc(b->d, nc);
    if (!np) return 0;
    b->d = np;
    b->cap = nc;
    return 1;
}
static int buf_push(Buf *b, const void *p, size_t n) {
    if (!buf_reserve(b, n)) return 0;
    if (n) memcpy(b->d + b->len, p, n);
    b->len += n;
    return 1;
}
static int buf_fit(Buf *b, size_t want) {
    if (want <= b->cap) return 1;
    return buf_reserve(b, want - b->cap);
}
static void buf_free(Buf *b) { free(b->d); b->d = NULL; b->len = b->cap = 0; }

static int write_varint(Buf *b, uint32_t v) {
    uint8_t tmp[5];
    size_t n = 0;
    while (v >= 0x80u) {
        tmp[n++] = (uint8_t)((v & 0x7Fu) | 0x80u);
        v >>= 7;
    }
    tmp[n++] = (uint8_t)v;
    return buf_push(b, tmp, n);
}

/* Bounded LEB128 u32: at most 5 bytes, the 5th byte contributes <= 4 bits. */
static ErrCode read_varint(const uint8_t *p, size_t n, size_t *pos, uint32_t *out) {
    uint32_t v = 0;
    for (int i = 0; i < 5; i++) {
        if (*pos >= n) return ERR_TRUNCATED;
        uint8_t b = p[(*pos)++];
        if (i == 4) {
            if (b & 0x80u) return ERR_BAD_VARINT;   /* more than 5 bytes */
            if (b > 0x0Fu) return ERR_BAD_VARINT;  /* u32 overflow */
            v |= (uint32_t)b << 28;
            *out = v;
            return ERR_OK;
        }
        v |= (uint32_t)(b & 0x7Fu) << (7 * i);
        if (!(b & 0x80u)) {
            *out = v;
            return ERR_OK;
        }
    }
    return ERR_BAD_VARINT;
}

/* ============================== LZ codec ============================== */

/*
 * Stream format (per block):
 *   ctrl 0x00..0x7F : literal run of ctrl+1 bytes
 *   ctrl 0x80..0xFF : back copy, len=(ctrl&0x7F)+3, followed by u16le dist
 */

static ErrCode lz_decompress(const uint8_t *in, size_t clen,
                             uint8_t *out, size_t ulen) {
    size_t sp = 0, dp = 0;
    while (sp < clen) {
        uint8_t ctrl = in[sp++];
        if ((ctrl & 0x80u) == 0) {
            size_t run = (size_t)ctrl + 1u;
            if (run > clen - sp) return ERR_TRUNCATED;
            if (run > ulen - dp) return ERR_BAD_COMPRESS;
            memcpy(out + dp, in + sp, run);
            sp += run;
            dp += run;
        } else {
            if (clen - sp < 2u) return ERR_TRUNCATED;
            uint16_t dist = rd_le16(in + sp);
            sp += 2;
            size_t mlen = (size_t)(ctrl & 0x7Fu) + 3u;
            if (dist < 1u || (size_t)dist > dp || mlen > ulen - dp)
                return ERR_BAD_COMPRESS;
            for (size_t k = 0; k < mlen; k++) {
                out[dp] = out[dp - (size_t)dist];
                dp++;
            }
        }
    }
    if (dp != ulen) return ERR_BAD_COMPRESS;
    return ERR_OK;
}

#define LZ_HASH_BITS 14
#define LZ_HASH_SIZE (1u << LZ_HASH_BITS)
#define LZ_MAX_MATCH 130u

static uint32_t lz_hash3(const uint8_t *p) {
    uint32_t h = (uint32_t)p[0] * 65537u ^ (uint32_t)p[1] * 257u ^ (uint32_t)p[2];
    return h & (LZ_HASH_SIZE - 1u);
}

static int lz_compress(const uint8_t *in, size_t n, Buf *out) {
    int32_t *tab = (int32_t *)malloc(sizeof(int32_t) * LZ_HASH_SIZE);
    if (!tab) return 0;
    for (uint32_t i = 0; i < LZ_HASH_SIZE; i++) tab[i] = -1;
    int ok = 1;
    size_t i = 0, lit = 0;
    while (i < n) {
        size_t best = 0, cand = 0;
        if (i + 3 <= n) {
            uint32_t h = lz_hash3(in + i);
            int32_t c = tab[h];
            tab[h] = (int32_t)i;
            if (c >= 0) {
                size_t cp = (size_t)c;
                if (i - cp <= 65535u &&
                    in[cp] == in[i] && in[cp + 1] == in[i + 1] &&
                    in[cp + 2] == in[i + 2]) {
                    size_t lim = n - i < LZ_MAX_MATCH ? n - i : LZ_MAX_MATCH;
                    size_t l = 3;
                    while (l < lim && in[cp + l] == in[i + l]) l++;
                    best = l;
                    cand = cp;
                }
            }
        }
        if (best >= 3) {
            size_t p = lit;
            while (p < i) {
                size_t run = i - p;
                if (run > 128u) run = 128u;
                if (!buf_reserve(out, 1 + run)) { ok = 0; goto lz_done; }
                out->d[out->len++] = (uint8_t)(run - 1u);
                memcpy(out->d + out->len, in + p, run);
                out->len += run;
                p += run;
            }
            uint16_t dist = (uint16_t)(i - cand);
            uint8_t hdr[3];
            hdr[0] = (uint8_t)(0x80u | (uint8_t)(best - 3u));
            wr_le16(hdr + 1, dist);
            if (!buf_push(out, hdr, 3)) { ok = 0; goto lz_done; }
            for (size_t j = i + 1; j < i + best && j + 3 <= n; j++)
                tab[lz_hash3(in + j)] = (int32_t)j;
            i += best;
            lit = i;
        } else {
            i++;
        }
    }
    while (lit < n) {
        size_t run = n - lit;
        if (run > 128u) run = 128u;
        if (!buf_reserve(out, 1 + run)) { ok = 0; goto lz_done; }
        out->d[out->len++] = (uint8_t)(run - 1u);
        memcpy(out->d + out->len, in + lit, run);
        out->len += run;
        lit += run;
    }
lz_done:
    free(tab);
    return ok;
}

/* ============================== builder ============================== */

/* Read one whole line (without the trailing newline).
 * Returns 1 on data, 0 on clean EOF, -1 on allocation failure. */
static int read_full_line(FILE *f, Buf *b) {
    b->len = 0;
    int any = 0, c;
    while ((c = fgetc(f)) != EOF && c != '\n') {
        if (!buf_reserve(b, 1)) return -1;
        b->d[b->len++] = (uint8_t)c;
        any = 1;
    }
    return any ? 1 : 0;
}

static void put_descriptor(uint8_t *p, uint64_t off, uint32_t comp_len,
                           uint32_t uncomp_len, uint8_t codec,
                           uint32_t crc, uint32_t entry_count) {
    wr_le64(p, off);
    wr_le32(p + 8, comp_len);
    wr_le32(p + 12, uncomp_len);
    p[16] = codec;
    p[17] = 0;
    wr_le16(p + 18, 0);
    wr_le32(p + 20, crc);
    wr_le32(p + 24, entry_count);
}
static int build_from_tsv(const char *tsv_path, const char *out_path, int use_lz) {
    FILE *in = fopen(tsv_path, "rb");
    if (!in) return 0;
    FILE *out = fopen(out_path, "wb");
    if (!out) { fclose(in); return 0; }

    int rc = 0;
    Buf line = { 0 }, raw = { 0 }, prev = { 0 }, dir = { 0 }, lz = { 0 };
    uint32_t blk_entries = 0, block_count = 0;
    uint64_t total_keys = 0;

    if (fwrite(HEAD_MAGIC, 1, HEADER_SIZE, out) != HEADER_SIZE) goto build_fail;

    int more;
    while ((more = read_full_line(in, &line)) != 0) {
        if (more < 0) goto build_fail;
        size_t l = line.len;
        while (l > 0 && (line.d[l - 1] == '\n' || line.d[l - 1] == '\r')) l--;
        if (l == 0) continue;
        uint8_t *tab = (uint8_t *)memchr(line.d, '\t', l);
        if (!tab) goto build_fail;
        size_t kl = (size_t)(tab - line.d);
        size_t vl = l - kl - 1;
        if (kl < 1 || kl > MAX_KEY_LEN) goto build_fail;

        const uint8_t *kp = line.d;
        const uint8_t *vp = tab + 1;
        size_t sh = 0;
        while (sh < kl && sh < prev.len && kp[sh] == prev.d[sh]) sh++;

        if (!write_varint(&raw, (uint32_t)sh) ||
            !write_varint(&raw, (uint32_t)(kl - sh)) ||
            !write_varint(&raw, (uint32_t)vl) ||
            !buf_push(&raw, kp + sh, kl - sh) ||
            !buf_push(&raw, vp, vl))
            goto build_fail;

        prev.len = 0;
        if (!buf_push(&prev, kp, kl)) goto build_fail;
        blk_entries++;
        total_keys++;

        if (raw.len >= 16384u) {
            uint64_t off = (uint64_t)ftell(out);
            uint8_t codec = 0;
            size_t payload_len = raw.len;
            const uint8_t *payload = raw.d;
            if (use_lz) {
                lz.len = 0;
                if (!lz_compress(raw.d, raw.len, &lz)) goto build_fail;
                if (lz.len < raw.len) {
                    codec = 1;
                    payload = lz.d;
                    payload_len = lz.len;
                }
            }
            uint32_t payload_crc = crc32_calc(payload, payload_len);
            if (fwrite(payload, 1, payload_len, out) != payload_len) goto build_fail;
            uint8_t desc[DESC_SIZE];
            put_descriptor(desc, off, (uint32_t)payload_len, (uint32_t)raw.len,
                           codec, payload_crc, blk_entries);
            if (!buf_push(&dir, desc, DESC_SIZE)) goto build_fail;
            raw.len = 0;
            prev.len = 0;
            blk_entries = 0;
            block_count++;
        }
    }
    if (blk_entries > 0) {
        uint64_t off = (uint64_t)ftell(out);
        uint8_t codec = 0;
        size_t payload_len = raw.len;
        const uint8_t *payload = raw.d;
        if (use_lz) {
            lz.len = 0;
            if (!lz_compress(raw.d, raw.len, &lz)) goto build_fail;
            if (lz.len < raw.len) {
                codec = 1;
                payload = lz.d;
                payload_len = lz.len;
            }
        }
        uint32_t payload_crc = crc32_calc(payload, payload_len);
        if (fwrite(payload, 1, payload_len, out) != payload_len) goto build_fail;
        uint8_t desc[DESC_SIZE];
        put_descriptor(desc, off, (uint32_t)payload_len, (uint32_t)raw.len,
                       codec, payload_crc, blk_entries);
        if (!buf_push(&dir, desc, DESC_SIZE)) goto build_fail;
        raw.len = 0;
        block_count++;
    }
    uint64_t dir_off = (uint64_t)ftell(out);
    uint32_t dir_len = (uint32_t)dir.len + 4u;
    uint8_t dcrc[4];
    wr_le32(dcrc, crc32_calc(dir.d, dir.len));
    if (!buf_push(&dir, dcrc, 4)) goto build_fail;
    if (fwrite(dir.d, 1, dir.len, out) != dir.len) goto build_fail;

    uint8_t foot[FOOTER_SIZE];
    memset(foot, 0, sizeof(foot));
    wr_le64(foot, dir_off);
    wr_le32(foot + 8, dir_len);
    wr_le32(foot + 12, block_count);
    wr_le64(foot + 16, total_keys);
    memcpy(foot + 36, FOOT_MAGIC, 4);
    if (fwrite(foot, 1, FOOTER_SIZE, out) != FOOTER_SIZE) goto build_fail;
    if (fclose(out) != 0) { out = NULL; goto build_fail; }
    fclose(in);
    buf_free(&line); buf_free(&raw); buf_free(&prev);
    buf_free(&dir); buf_free(&lz);
    return 1;

build_fail:
    if (out) fclose(out);
    fclose(in);
    buf_free(&line); buf_free(&raw); buf_free(&prev);
    buf_free(&dir); buf_free(&lz);
    return rc;
}

/* ============================== scanner ============================== */

typedef struct {
    uint64_t off;
    uint32_t comp_len, uncomp_len, entry_count, crc;
    uint8_t codec, flags;
    uint16_t reserved;
} Desc;

typedef struct {
    uint32_t blocks;
    uint64_t keys, val_bytes, uncomp_bytes, digest;
    int found;
    char value[256];
} ScanResult;

static int read_at(FILE *f, uint64_t off, void *buf, size_t n) {
    if (fseek(f, (long)off, SEEK_SET) != 0) return 0;
    return n == 0 || fread(buf, 1, n, f) == n;
}

static int range_add_ok(uint64_t off, uint64_t len) {
    return off <= UINT64_MAX - len;
}
static int ranges_disjoint(uint64_t a, uint64_t alen, uint64_t b, uint64_t blen) {
    return a + alen <= b || b + blen <= a;
}
static ErrCode scan_file(const char *path, const char *qkey, ScanResult *res) {
    memset(res, 0, sizeof(*res));
    res->digest = FNV_OFFSET_BASIS;

    FILE *f = fopen(path, "rb");
    if (!f) return ERR_IO;

    ErrCode err = ERR_OK;
    Buf dirbuf = { 0 }, comp = { 0 }, dec = { 0 }, bloombuf = { 0 };
    Buf kprev = { 0 }, kcur = { 0 };
    Desc *descs = NULL;

    if (fseek(f, 0, SEEK_END) != 0) { err = ERR_IO; goto scan_out; }
    long szl = ftell(f);
    if (szl < 0) { err = ERR_IO; goto scan_out; }
    uint64_t sz = (uint64_t)szl;

    uint8_t hdr[HEADER_SIZE], foot[FOOTER_SIZE];

    if (sz < HEADER_SIZE || !read_at(f, 0, hdr, HEADER_SIZE) ||
        memcmp(hdr, HEAD_MAGIC, HEADER_SIZE) != 0) {
        err = ERR_BAD_MAGIC;
        goto scan_out;
    }

    if (sz < HEADER_SIZE + FOOTER_SIZE ||
        !read_at(f, sz - FOOTER_SIZE, foot, FOOTER_SIZE)) {
        err = ERR_BAD_FOOTER;
        goto scan_out;
    }
    if (memcmp(foot + 36, FOOT_MAGIC, 4) != 0) {
        err = ERR_BAD_FOOTER;
        goto scan_out;
    }
    uint64_t dir_off     = rd_le64(foot);
    uint32_t dir_len     = rd_le32(foot + 8);
    uint32_t block_count = rd_le32(foot + 12);
    uint64_t total_keys  = rd_le64(foot + 16);
    uint64_t bloom_off   = rd_le64(foot + 24);
    uint32_t bloom_len   = rd_le32(foot + 32);
    if (block_count > MAX_BLOCK_COUNT) { err = ERR_BAD_FOOTER; goto scan_out; }
    uint64_t dir_need = (uint64_t)block_count * DESC_SIZE + 4u;
    if ((uint64_t)dir_len != dir_need) { err = ERR_BAD_FOOTER; goto scan_out; }
    if (dir_off < HEADER_SIZE || !range_add_ok(dir_off, dir_len) ||
        dir_off + dir_len > sz - FOOTER_SIZE) {
        err = ERR_BAD_FOOTER;
        goto scan_out;
    }

    if (!buf_fit(&dirbuf, dir_len)) { err = ERR_IO; goto scan_out; }
    if (!read_at(f, dir_off, dirbuf.d, dir_len)) { err = ERR_TRUNCATED; goto scan_out; }
    dirbuf.len = dir_len;
    size_t desc_bytes = (size_t)block_count * DESC_SIZE;
    if (crc32_calc(dirbuf.d, desc_bytes) != rd_le32(dirbuf.d + desc_bytes)) {
        err = ERR_BAD_CRC;
        goto scan_out;
    }

    descs = (Desc *)calloc(block_count ? block_count : 1, sizeof(Desc));
    if (!descs) { err = ERR_IO; goto scan_out; }

    uint64_t sum_uncomp = 0, sum_entries = 0;
    for (uint32_t i = 0; i < block_count; i++) {
        const uint8_t *p = dirbuf.d + (size_t)i * DESC_SIZE;
        Desc *d = &descs[i];
        d->off = rd_le64(p);
        d->comp_len = rd_le32(p + 8);
        d->uncomp_len = rd_le32(p + 12);
        d->codec = p[16];
        d->flags = p[17];
        d->reserved = rd_le16(p + 18);
        d->crc = rd_le32(p + 20);
        d->entry_count = rd_le32(p + 24);

        if (d->codec > 1u || d->flags != 0u || d->reserved != 0u) {
            err = ERR_BAD_BLOCK; goto scan_out;
        }
        if (d->codec == 0u && d->comp_len != d->uncomp_len) {
            err = ERR_BAD_BLOCK; goto scan_out;
        }
        if (d->uncomp_len > MAX_BLOCK_UNCOMP) { err = ERR_BOMB_LIMIT; goto scan_out; }
        if (d->uncomp_len > MAX_TOTAL_UNCOMP - sum_uncomp) {
            err = ERR_BOMB_LIMIT; goto scan_out;
        }
        sum_uncomp += d->uncomp_len;
        sum_entries += d->entry_count;
    }
    /* ---- optional bloom filter block (validated before block offsets) ---- */
    if (bloom_len == 0u) {
        if (bloom_off != 0u) { err = ERR_BAD_BLOOM; goto scan_out; }
    } else {
        if (bloom_len > MAX_BLOOM_LEN) { err = ERR_BAD_BLOOM; goto scan_out; }
        if (bloom_off < HEADER_SIZE || !range_add_ok(bloom_off, bloom_len) ||
            bloom_off + bloom_len > sz - FOOTER_SIZE) {
            err = ERR_BAD_BLOOM; goto scan_out;
        }
        if (!ranges_disjoint(bloom_off, bloom_len, dir_off, dir_len)) {
            err = ERR_BAD_BLOOM; goto scan_out;
        }
        for (uint32_t i = 0; i < block_count; i++) {
            if (!ranges_disjoint(bloom_off, bloom_len,
                                 descs[i].off, descs[i].comp_len)) {
                err = ERR_BAD_BLOOM; goto scan_out;
            }
        }
        if (bloom_len < 9u) { err = ERR_BAD_BLOOM; goto scan_out; }
        if (!buf_fit(&bloombuf, bloom_len)) { err = ERR_IO; goto scan_out; }
        if (!read_at(f, bloom_off, bloombuf.d, bloom_len)) {
            err = ERR_TRUNCATED; goto scan_out;
        }
        bloombuf.len = bloom_len;
        uint32_t bit_count = rd_le32(bloombuf.d);
        if (bit_count == 0u) { err = ERR_BAD_BLOOM; goto scan_out; }
        uint64_t expect = 4u + (((uint64_t)bit_count + 7u) / 8u) + 4u;
        if (expect != (uint64_t)bloom_len) { err = ERR_BAD_BLOOM; goto scan_out; }
        uint32_t got_crc = rd_le32(bloombuf.d + bloom_len - 4u);
        if (crc32_calc(bloombuf.d, bloom_len - 4u) != got_crc) {
            err = ERR_BAD_CRC; goto scan_out;
        }
    }

    /* ---- block offset ranges: inside data region, monotonic, disjoint ---- */
    uint64_t data_end = dir_off;
    if (bloom_len > 0u && bloom_off < data_end) data_end = bloom_off;
    uint64_t prev_end = HEADER_SIZE;
    for (uint32_t i = 0; i < block_count; i++) {
        Desc *d = &descs[i];
        if (d->off < prev_end) { err = ERR_BAD_OFFSET; goto scan_out; }
        if (!range_add_ok(d->off, d->comp_len)) { err = ERR_BAD_OFFSET; goto scan_out; }
        uint64_t end = d->off + d->comp_len;
        if (end > data_end) { err = ERR_BAD_OFFSET; goto scan_out; }
        prev_end = end;
    }

    if (sum_entries != total_keys) { err = ERR_BAD_COUNT; goto scan_out; }
    if (!buf_fit(&kprev, MAX_KEY_LEN) || !buf_fit(&kcur, MAX_KEY_LEN)) {
        err = ERR_IO; goto scan_out;
    }
    size_t prev_klen = 0;
    int have_prev = 0;

    for (uint32_t bi = 0; bi < block_count; bi++) {
        Desc *d = &descs[bi];

        if (d->comp_len > 0u) {
            if (!buf_fit(&comp, d->comp_len)) { err = ERR_IO; goto scan_out; }
            if (!read_at(f, d->off, comp.d, d->comp_len)) {
                err = ERR_TRUNCATED; goto scan_out;
            }
            comp.len = d->comp_len;
        } else {
            comp.len = 0;
        }
        if (crc32_calc(comp.d, comp.len) != d->crc) { err = ERR_BAD_CRC; goto scan_out; }

        const uint8_t *payload;
        size_t plen;
        if (d->codec == 0u) {
            payload = comp.d;
            plen = comp.len;
        } else {
            if (!buf_fit(&dec, d->uncomp_len ? d->uncomp_len : 1u)) {
                err = ERR_IO; goto scan_out;
            }
            err = lz_decompress(comp.d, comp.len, dec.d, d->uncomp_len);
            if (err != ERR_OK) goto scan_out;
            payload = dec.d;
            plen = d->uncomp_len;
        }

        size_t pos = 0;
        size_t block_prev_len = 0;
        for (uint32_t ei = 0; ei < d->entry_count; ei++) {
            uint32_t sh, un, vl;
            err = read_varint(payload, plen, &pos, &sh);
            if (err != ERR_OK) goto scan_out;
            err = read_varint(payload, plen, &pos, &un);
            if (err != ERR_OK) goto scan_out;
            err = read_varint(payload, plen, &pos, &vl);
            if (err != ERR_OK) goto scan_out;

            if (ei == 0u) {
                if (sh != 0u) { err = ERR_BAD_PREFIX; goto scan_out; }
            } else if (sh > block_prev_len) {
                err = ERR_BAD_PREFIX; goto scan_out;
            }
            if (sh > MAX_KEY_LEN || un > MAX_KEY_LEN) { err = ERR_BAD_KEY; goto scan_out; }
            uint64_t kl64 = (uint64_t)sh + (uint64_t)un;
            if (kl64 < 1u || kl64 > MAX_KEY_LEN) { err = ERR_BAD_KEY; goto scan_out; }
            size_t kl = (size_t)kl64;

            if (un > plen - pos) { err = ERR_TRUNCATED; goto scan_out; }
            size_t after_suffix = pos + un;
            if (vl > plen - after_suffix) { err = ERR_TRUNCATED; goto scan_out; }

            memcpy(kcur.d, kprev.d, sh);
            memcpy(kcur.d + sh, payload + pos, un);
            const uint8_t *valp = payload + after_suffix;

            if (have_prev) {
                size_t cmplen = prev_klen < kl ? prev_klen : kl;
                int c = memcmp(kcur.d, kprev.d, cmplen);
                if (c == 0)
                    c = (kl == prev_klen) ? 0 : (kl < prev_klen ? -1 : 1);
                if (c <= 0) { err = ERR_BAD_ORDER; goto scan_out; }
            }

            res->digest = fnv1a_step(res->digest, kcur.d, kl);
            uint8_t sep = 0x1F;
            res->digest = fnv1a_step(res->digest, &sep, 1);
            res->digest = fnv1a_step(res->digest, valp, vl);
            res->keys++;
            res->val_bytes += vl;
            if (qkey) {
                size_t ql = strlen(qkey);
                if (ql == kl && memcmp(qkey, kcur.d, kl) == 0) {
                    res->found = 1;
                    size_t cp = vl < 255u ? vl : 255u;
                    memcpy(res->value, valp, cp);
                    res->value[cp] = 0;
                }
            }

            Buf tmp = kprev; kprev = kcur; kcur = tmp;
            block_prev_len = kl;
            prev_klen = kl;
            have_prev = 1;
            pos = after_suffix + vl;
        }
        if (pos != plen) { err = ERR_TRAILING; goto scan_out; }
    }

    res->blocks = block_count;
    res->uncomp_bytes = sum_uncomp;

scan_out:
    if (f) fclose(f);
    buf_free(&dirbuf); buf_free(&comp); buf_free(&dec);
    buf_free(&bloombuf); buf_free(&kprev); buf_free(&kcur);
    free(descs);
    return err;
}

/* ============================== bench ============================== */

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int run_bench(void) {
    FILE *t = fopen("bench_tmp.tsv", "wb");
    if (!t) return 1;
    char vbuf[97];
    memset(vbuf, 'V', 96);
    vbuf[96] = 0;
    for (int i = 0; i < 327680; i++)
        fprintf(t, "k/%04d/%08d\t%s\n", i / 640, i, vbuf);
    fclose(t);
    if (!build_from_tsv("bench_tmp.tsv", "bench_tmp.idx3", 0)) {
        remove("bench_tmp.tsv");
        return 1;
    }
    remove("bench_tmp.tsv");

    ScanResult res;
    double t0 = now_sec();
    for (int r = 0; r < 8; r++) {
        if (scan_file("bench_tmp.idx3", NULL, &res) != ERR_OK) {
            remove("bench_tmp.idx3");
            return 1;
        }
    }
    double dt = now_sec() - t0;
    remove("bench_tmp.idx3");

    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    double total_mib = (double)res.uncomp_bytes * 8.0 / 1048576.0;
    double mb_s = dt > 1e-9 ? total_mib / dt : 9999.0;
    printf("{\"ok\":true,\"blocks\":%u,\"keys\":%" PRIu64
           ",\"uncomp_bytes\":%" PRIu64 ",\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%ld}\n",
           res.blocks, res.keys, res.uncomp_bytes, dt, mb_s, ru.ru_maxrss);
    return 0;
}

/* ============================== main ============================== */

int main(int argc, char **argv) {
    crc_init();
    if (argc < 2) return 2;

    if (strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (strcmp(argv[1], "build") == 0 && argc >= 4) {
        int use_lz = (argc >= 5 && strcmp(argv[4], "--lz") == 0);
        if (!build_from_tsv(argv[2], argv[3], use_lz)) return 1;
        printf("{\"ok\":true}\n");
        return 0;
    }
    if (strcmp(argv[1], "scan") == 0 && argc >= 3) {
        const char *qk = (argc >= 5 && strcmp(argv[3], "--get") == 0) ? argv[4] : NULL;
        ScanResult res;
        ErrCode e = scan_file(argv[2], qk, &res);
        if (e != ERR_OK) {
            printf("{\"ok\":false,\"error\":\"%s\"}\n", err_name(e));
            return 1;
        }
        if (qk) {
            printf("{\"ok\":true,\"blocks\":%u,\"keys\":%" PRIu64
                   ",\"digest\":\"%016" PRIx64 "\",\"found\":%s,\"value\":\"%s\"}\n",
                   res.blocks, res.keys, res.digest,
                   res.found ? "true" : "false", res.value);
        } else {
            printf("{\"ok\":true,\"blocks\":%u,\"keys\":%" PRIu64
                   ",\"val_bytes\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\"}\n",
                   res.blocks, res.keys, res.val_bytes, res.digest);
        }
        return 0;
    }
    return 2;
}
