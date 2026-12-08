#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define TYPE_INT64 0u
#define TYPE_STR_DICT 1u
#define CODEC_PLAIN 0u
#define CODEC_RLE_BP 1u
#define CODEC_DELTA_ZZ 2u
#define CODEC_DICT_RLE 3u

static uint32_t crc32_table[256];
static bool crc32_ready = false;

static void init_crc32(void) {
    if (crc32_ready) return;
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int j = 0; j < 8; ++j) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc32_table[i] = c;
    }
    crc32_ready = true;
}

static uint32_t calc_crc32(const uint8_t *data, size_t len) {
    init_crc32();
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) c = crc32_table[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

static uint16_t rd_u16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t rd_u32(const uint8_t *p) { return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint64_t rd_u64(const uint8_t *p) { uint64_t v = 0; for (int i = 0; i < 8; ++i) v |= ((uint64_t)p[i]) << (i * 8); return v; }
static void wr_u16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr_u32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; ++i) p[i] = (uint8_t)(v >> (i * 8)); }
static void wr_u64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; ++i) p[i] = (uint8_t)(v >> (i * 8)); }

static uint64_t fnv1a_bytes(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= 1099511628211ULL; }
    return h;
}
static uint64_t fnv1a_byte(uint64_t h, uint8_t b) { h ^= b; return h * 1099511628211ULL; }
static uint64_t fnv1a_u32(uint64_t h, uint32_t v) { uint8_t b[4]; wr_u32(b, v); return fnv1a_bytes(h, b, 4); }
static uint64_t fnv1a_u64(uint64_t h, uint64_t v) { uint8_t b[8]; wr_u64(b, v); return fnv1a_bytes(h, b, 8); }

static uint64_t read_uleb_naive(const uint8_t *buf, size_t *pos) {
    uint64_t v = 0;
    int shift = 0;
    while (true) {
        uint8_t b = buf[(*pos)++];
        v |= ((uint64_t)(b & 0x7Fu)) << shift;
        if ((b & 0x80u) == 0u) return v;
        shift += 7;
    }
}

static uint64_t zz_enc(int64_t v) { return ((uint64_t)v << 1) ^ (uint64_t)(v >> 63); }
static int64_t zz_dec(uint64_t z) { return (int64_t)((z >> 1) ^ -(int64_t)(z & 1u)); }

typedef struct { uint8_t *data; size_t len, cap; } ByteBuf;
static void bb_push(ByteBuf *b, const void *src, size_t n) {
    if (b->len + n > b->cap) {
        b->cap = b->cap ? b->cap * 2 + n : 4096 + n;
        b->data = (uint8_t *)realloc(b->data, b->cap);
    }
    if (n) memcpy(b->data + b->len, src, n);
    b->len += n;
}
static void bb_u8(ByteBuf *b, uint8_t v) { bb_push(b, &v, 1); }
static void bb_uleb(ByteBuf *b, uint64_t v) {
    do { uint8_t c = (uint8_t)(v & 0x7Fu); v >>= 7; if (v) c |= 0x80u; bb_u8(b, c); } while (v);
}

static uint8_t *read_all(const char *path, size_t *out_len) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    uint8_t *buf = (uint8_t *)malloc((size_t)(sz > 0 ? sz : 1));
    if (sz > 0) fread(buf, 1, (size_t)sz, fp);
    fclose(fp);
    *out_len = (size_t)sz;
    return buf;
}

typedef struct {
    uint8_t ctype, codec, has_nulls;
    const uint8_t *bm;
    uint32_t nn;
    int64_t *ints;
    char **strs;
} NaiveCol;

static bool bm_get(const uint8_t *bm, uint32_t r) { return (bm[r >> 3] & (1u << (r & 7u))) != 0u; }

static int decode_naive(const uint8_t *buf, size_t len, const char *dump_path, bool quiet, uint64_t *out_ck) {
    if (len < 20u || memcmp(buf, "CFR1", 4) != 0) {
        if (!quiet) printf("{\"error\":\"BAD_MAGIC\"}\n");
        return 1;
    }
    uint16_t ncols = rd_u16(buf + 6);
    uint32_t nrows = rd_u32(buf + 8);
    size_t pos = 20u;
    NaiveCol *cols = (NaiveCol *)calloc(ncols, sizeof(NaiveCol));
    uint64_t nulls = 0;
    uint64_t h = 14695981039346656037ULL;

    for (uint16_t ci = 0; ci < ncols; ++ci) {
        cols[ci].ctype = buf[pos];
        cols[ci].codec = buf[pos + 1];
        cols[ci].has_nulls = buf[pos + 2];
        pos += 7u;
        uint32_t nn = nrows;
        if (cols[ci].has_nulls) {
            size_t bmb = (nrows + 7u) / 8u;
            cols[ci].bm = buf + pos;
            pos += bmb;
            nn = 0;
            for (uint32_t r = 0; r < nrows; ++r) if (bm_get(cols[ci].bm, r)) nn++;
        }
        cols[ci].nn = nn;
        nulls += (nrows - nn);

        if (cols[ci].ctype == TYPE_INT64) {
            cols[ci].ints = (int64_t *)malloc((size_t)nrows * sizeof(int64_t));
            if (cols[ci].codec == CODEC_PLAIN) {
                for (uint32_t i = 0; i < nn; ++i) { cols[ci].ints[i] = (int64_t)rd_u64(buf + pos); pos += 8; }
            } else if (cols[ci].codec == CODEC_RLE_BP) {
                uint8_t bw = buf[pos++];
                int64_t base = (int64_t)rd_u64(buf + pos); pos += 8;
                uint32_t done = 0;
                uint8_t byte_w = (uint8_t)((bw + 7u) / 8u);
                while (done < nn) {
                    uint64_t hdr = read_uleb_naive(buf, &pos);
                    if ((hdr & 1u) == 0u) {
                        uint32_t cnt = (uint32_t)(hdr >> 1);
                        uint64_t raw = 0;
                        for (uint8_t i = 0; i < byte_w; ++i) raw |= ((uint64_t)buf[pos++]) << (i * 8);
                        for (uint32_t k = 0; k < cnt; ++k) cols[ci].ints[done++] = (int64_t)((uint64_t)base + raw);
                    } else {
                        uint32_t groups = (uint32_t)(hdr >> 1);
                        const uint8_t *bp = buf + pos;
                        pos += (size_t)groups * bw;
                        uint64_t bit = 0;
                        for (uint32_t s = 0; s < groups * 8u; ++s) {
                            uint64_t v = 0;
                            for (uint8_t b = 0; b < bw; ++b) {
                                uint64_t idx = (bit + b) >> 3;
                                uint32_t off = (uint32_t)((bit + b) & 7u);
                                v |= ((uint64_t)((bp[idx] >> off) & 1u)) << b;
                            }
                            bit += bw;
                            if (done < nn) cols[ci].ints[done++] = (int64_t)((uint64_t)base + v);
                        }
                    }
                }
            } else if (cols[ci].codec == CODEC_DELTA_ZZ) {
                uint64_t acc = 0;
                for (uint32_t i = 0; i < nn; ++i) {
                    int64_t d = zz_dec(read_uleb_naive(buf, &pos));
                    acc = (i == 0u) ? (uint64_t)d : (acc + (uint64_t)d);
                    cols[ci].ints[i] = (int64_t)acc;
                }
            }
            uint32_t k = 0;
            for (uint32_t r = 0; r < nrows; ++r) {
                if (cols[ci].has_nulls && !bm_get(cols[ci].bm, r)) h = fnv1a_byte(h, 0x00u);
                else { h = fnv1a_byte(h, 0x01u); h = fnv1a_u64(h, (uint64_t)cols[ci].ints[k++]); }
            }
        } else {
            uint32_t dsz = (uint32_t)read_uleb_naive(buf, &pos);
            char **dict = (char **)malloc((size_t)dsz * sizeof(char *));
            uint32_t *dlen = (uint32_t *)malloc((size_t)dsz * sizeof(uint32_t));
            for (uint32_t i = 0; i < dsz; ++i) {
                dlen[i] = (uint32_t)read_uleb_naive(buf, &pos);
                dict[i] = (char *)malloc(dlen[i] + 1u);
                memcpy(dict[i], buf + pos, dlen[i]);
                dict[i][dlen[i]] = '\0';
                pos += dlen[i];
            }
            uint8_t bw = buf[pos++];
            cols[ci].strs = (char **)malloc((size_t)(nn ? nn : 1) * sizeof(char *));
            uint32_t done = 0;
            uint8_t byte_w = (uint8_t)((bw + 7u) / 8u);
            while (done < nn) {
                uint64_t hdr = read_uleb_naive(buf, &pos);
                if ((hdr & 1u) == 0u) {
                    uint32_t cnt = (uint32_t)(hdr >> 1);
                    uint64_t idx = 0;
                    for (uint8_t i = 0; i < byte_w; ++i) idx |= ((uint64_t)buf[pos++]) << (i * 8);
                    for (uint32_t k = 0; k < cnt; ++k) {
                        cols[ci].strs[done] = (char *)malloc(dlen[idx] + 1u);
                        memcpy(cols[ci].strs[done], dict[idx], dlen[idx] + 1u);
                        done++;
                    }
                } else {
                    uint32_t groups = (uint32_t)(hdr >> 1);
                    const uint8_t *bp = buf + pos;
                    pos += (size_t)groups * bw;
                    uint64_t bit = 0;
                    for (uint32_t s = 0; s < groups * 8u; ++s) {
                        uint64_t idx = 0;
                        for (uint8_t b = 0; b < bw; ++b) {
                            uint64_t bi = (bit + b) >> 3;
                            uint32_t bo = (uint32_t)((bit + b) & 7u);
                            idx |= ((uint64_t)((bp[bi] >> bo) & 1u)) << b;
                        }
                        bit += bw;
                        if (done < nn) {
                            cols[ci].strs[done] = (char *)malloc(dlen[idx] + 1u);
                            memcpy(cols[ci].strs[done], dict[idx], dlen[idx] + 1u);
                            done++;
                        }
                    }
                }
            }
            uint32_t k = 0;
            for (uint32_t r = 0; r < nrows; ++r) {
                if (cols[ci].has_nulls && !bm_get(cols[ci].bm, r)) h = fnv1a_byte(h, 0x00u);
                else {
                    uint32_t sl = (uint32_t)strlen(cols[ci].strs[k]);
                    h = fnv1a_byte(h, 0x02u); h = fnv1a_u32(h, sl);
                    h = fnv1a_bytes(h, (const uint8_t *)cols[ci].strs[k], sl);
                    k++;
                }
            }
            for (uint32_t i = 0; i < dsz; ++i) free(dict[i]);
            free(dict); free(dlen);
        }
    }

    if (dump_path) {
        FILE *fp = fopen(dump_path, "wb");
        for (uint16_t c = 0; c < ncols; ++c) {
            const char *tag = cols[c].ctype == TYPE_STR_DICT ? "str:dict" :
                (cols[c].codec == CODEC_RLE_BP ? "int:rle" : (cols[c].codec == CODEC_DELTA_ZZ ? "int:delta" : "int:plain"));
            fprintf(fp, "%s%s", c ? "\t" : "", tag);
        }
        fputc('\n', fp);
        uint32_t *cur = (uint32_t *)calloc(ncols, sizeof(uint32_t));
        for (uint32_t r = 0; r < nrows; ++r) {
            for (uint16_t c = 0; c < ncols; ++c) {
                if (c) fputc('\t', fp);
                if (cols[c].has_nulls && !bm_get(cols[c].bm, r)) fputs("\\N", fp);
                else if (cols[c].ctype == TYPE_INT64) fprintf(fp, "%" PRId64, cols[c].ints[cur[c]++]);
                else fputs(cols[c].strs[cur[c]++], fp);
            }
            fputc('\n', fp);
        }
        free(cur);
        fclose(fp);
    }

    if (out_ck) *out_ck = h;
    if (!quiet) {
        printf("{\"rows\":%" PRIu32 ",\"cols\":%" PRIu16 ",\"nulls\":%" PRIu64 ",\"checksum\":\"%016" PRIx64 "\"}\n",
               nrows, ncols, nulls, h);
    }

    for (uint16_t c = 0; c < ncols; ++c) {
        free(cols[c].ints);
        if (cols[c].strs) {
            for (uint32_t i = 0; i < cols[c].nn; ++i) free(cols[c].strs[i]);
            free(cols[c].strs);
        }
    }
    free(cols);
    return 0;
}

static uint8_t bits_need(uint64_t m) { uint8_t b = 0; while (m) { m >>= 1; b++; } return b; }

static void enc_rle_bp(ByteBuf *out, const uint64_t *vals, uint32_t nn, uint8_t bw) {
    uint32_t i = 0;
    uint8_t byte_w = (uint8_t)((bw + 7u) / 8u);
    while (i < nn) {
        uint32_t run = 1;
        while (i + run < nn && vals[i + run] == vals[i]) run++;
        if (run >= 8u || (nn - i < 8u && run == nn - i)) {
            bb_uleb(out, ((uint64_t)run) << 1);
            for (uint8_t b = 0; b < byte_w; ++b) bb_u8(out, (uint8_t)(vals[i] >> (b * 8)));
            i += run;
        } else {
            uint32_t take = nn - i; if (take > 64u) take = 64u;
            uint32_t groups = (take + 7u) / 8u;
            bb_uleb(out, (((uint64_t)groups) << 1) | 1ULL);
            size_t nb = (size_t)groups * bw, st = out->len;
            uint8_t *z = (uint8_t *)calloc(nb ? nb : 1, 1);
            bb_push(out, z, nb); free(z);
            uint64_t bit = 0;
            for (uint32_t s = 0; s < groups * 8u; ++s) {
                uint64_t v = (i + s < nn) ? vals[i + s] : 0ULL;
                for (uint8_t b = 0; b < bw; ++b) {
                    if ((v >> b) & 1ULL) out->data[st + ((bit + b) >> 3)] |= (uint8_t)(1u << ((bit + b) & 7u));
                }
                bit += bw;
            }
            i += take;
        }
    }
}

static int encode_naive(const char *in_path, const char *out_path) {
    size_t flen = 0;
    uint8_t *raw = read_all(in_path, &flen);
    if (!raw) return 1;
    char *text = (char *)raw;
    char *nl = strchr(text, '\n');
    size_t hl = nl ? (size_t)(nl - text) : flen;
    if (hl && text[hl - 1] == '\r') hl--;
    uint8_t ctypes[64], codecs[64];
    uint16_t ncols = 0;
    size_t p = 0;
    while (p <= hl) {
        size_t q = p; while (q < hl && text[q] != '\t') q++;
        size_t sl = q - p;
        if (sl == 9 && memcmp(text + p, "int:plain", 9) == 0) { ctypes[ncols] = 0; codecs[ncols] = 0; }
        else if (sl == 7 && memcmp(text + p, "int:rle", 7) == 0) { ctypes[ncols] = 0; codecs[ncols] = 1; }
        else if (sl == 9 && memcmp(text + p, "int:delta", 9) == 0) { ctypes[ncols] = 0; codecs[ncols] = 2; }
        else { ctypes[ncols] = 1; codecs[ncols] = 3; }
        ncols++;
        if (q == hl) break;
        p = q + 1;
    }
    uint32_t nrows = 0;
    size_t cur = nl ? (size_t)(nl - text) + 1 : flen, sc = cur;
    while (sc < flen) { size_t e = sc; while (e < flen && text[e] != '\n') e++; if (e > sc) nrows++; sc = e < flen ? e + 1 : flen; }
    size_t bmb = (nrows + 7u) / 8u;
    uint8_t **bms = (uint8_t **)calloc(ncols, sizeof(uint8_t *));
    bool *hasn = (bool *)calloc(ncols, sizeof(bool));
    uint32_t *nns = (uint32_t *)calloc(ncols, sizeof(uint32_t));
    int64_t **ints = (int64_t **)calloc(ncols, sizeof(int64_t *));
    const char ***strs = (const char ***)calloc(ncols, sizeof(char **));
    uint32_t **slens = (uint32_t **)calloc(ncols, sizeof(uint32_t *));
    for (uint16_t c = 0; c < ncols; ++c) {
        bms[c] = (uint8_t *)calloc(bmb ? bmb : 1, 1);
        if (ctypes[c] == 0) ints[c] = (int64_t *)malloc((size_t)(nrows ? nrows : 1) * sizeof(int64_t));
        else { strs[c] = (const char **)malloc((size_t)(nrows ? nrows : 1) * sizeof(char *)); slens[c] = (uint32_t *)malloc((size_t)(nrows ? nrows : 1) * sizeof(uint32_t)); }
    }
    uint32_t r = 0;
    while (cur < flen) {
        size_t e = cur; while (e < flen && text[e] != '\n') e++;
        size_t tr = (e > cur && text[e - 1] == '\r') ? e - 1 : e;
        if (tr > cur) {
            size_t fp = cur;
            for (uint16_t c = 0; c < ncols; ++c) {
                size_t fq = fp; while (fq < tr && text[fq] != '\t') fq++;
                size_t fl = fq - fp;
                if (fl == 2 && text[fp] == '\\' && text[fp + 1] == 'N') hasn[c] = true;
                else {
                    bms[c][r >> 3] |= (uint8_t)(1u << (r & 7u));
                    if (ctypes[c] == 0) { char tmp[64]; memcpy(tmp, text + fp, fl); tmp[fl] = 0; ints[c][nns[c]++] = strtoll(tmp, NULL, 10); }
                    else { strs[c][nns[c]] = text + fp; slens[c][nns[c]] = (uint32_t)fl; nns[c]++; }
                }
                fp = fq < tr ? fq + 1 : tr;
            }
            r++;
        }
        cur = e < flen ? e + 1 : flen;
    }
    ByteBuf payload = {0};
    uint64_t uncomp = 0;
    for (uint16_t c = 0; c < ncols; ++c) {
        ByteBuf body = {0};
        if (hasn[c] && bmb) bb_push(&body, bms[c], bmb);
        uint32_t nn = nns[c];
        if (ctypes[c] == 0 && codecs[c] == 0) {
            uncomp += (uint64_t)nn * 8;
            for (uint32_t i = 0; i < nn; ++i) { uint8_t b[8]; wr_u64(b, (uint64_t)ints[c][i]); bb_push(&body, b, 8); }
        } else if (ctypes[c] == 0 && codecs[c] == 1) {
            uncomp += (uint64_t)nn * 8;
            int64_t mn = nn ? ints[c][0] : 0; for (uint32_t i = 1; i < nn; ++i) if (ints[c][i] < mn) mn = ints[c][i];
            uint64_t md = 0, *ds = (uint64_t *)malloc((size_t)(nn ? nn : 1) * sizeof(uint64_t));
            for (uint32_t i = 0; i < nn; ++i) { ds[i] = (uint64_t)ints[c][i] - (uint64_t)mn; if (ds[i] > md) md = ds[i]; }
            uint8_t bw = bits_need(md); bb_u8(&body, bw);
            uint8_t b8[8]; wr_u64(b8, (uint64_t)mn); bb_push(&body, b8, 8);
            enc_rle_bp(&body, ds, nn, bw); free(ds);
        } else if (ctypes[c] == 0 && codecs[c] == 2) {
            uncomp += (uint64_t)nn * 8;
            uint64_t prev = 0;
            for (uint32_t i = 0; i < nn; ++i) { uint64_t v = (uint64_t)ints[c][i]; bb_uleb(&body, zz_enc(i ? (int64_t)(v - prev) : (int64_t)v)); prev = v; }
        } else {
            const char **ds = (const char **)malloc((size_t)(nn ? nn : 1) * sizeof(char *));
            uint32_t *dl = (uint32_t *)malloc((size_t)(nn ? nn : 1) * sizeof(uint32_t));
            uint64_t *ix = (uint64_t *)malloc((size_t)(nn ? nn : 1) * sizeof(uint64_t));
            uint32_t dsz = 0;
            for (uint32_t i = 0; i < nn; ++i) {
                uncomp += slens[c][i];
                uint32_t f = dsz;
                for (uint32_t d = 0; d < dsz; ++d) if (dl[d] == slens[c][i] && memcmp(ds[d], strs[c][i], dl[d]) == 0) { f = d; break; }
                if (f == dsz) { ds[dsz] = strs[c][i]; dl[dsz] = slens[c][i]; dsz++; }
                ix[i] = f;
            }
            bb_uleb(&body, dsz);
            for (uint32_t d = 0; d < dsz; ++d) { bb_uleb(&body, dl[d]); bb_push(&body, ds[d], dl[d]); }
            uint8_t bw = dsz > 1 ? bits_need(dsz - 1) : 0; bb_u8(&body, bw);
            enc_rle_bp(&body, ix, nn, bw); free(ds); free(dl); free(ix);
        }
        uint8_t ch[7] = {ctypes[c], codecs[c], hasn[c] ? 1u : 0u, 0, 0, 0, 0};
        wr_u32(ch + 3, (uint32_t)body.len);
        bb_push(&payload, ch, 7); bb_push(&payload, body.data, body.len); free(body.data);
    }
    ByteBuf fr = {0}; uint8_t fh[20]; memcpy(fh, "CFR1", 4); fh[4] = 1; fh[5] = 1;
    wr_u16(fh + 6, ncols); wr_u32(fh + 8, nrows); wr_u32(fh + 12, (uint32_t)uncomp); wr_u32(fh + 16, (uint32_t)payload.len);
    bb_push(&fr, fh, 20); bb_push(&fr, payload.data, payload.len);
    uint32_t crc = calc_crc32(fr.data, fr.len); uint8_t cb[4]; wr_u32(cb, crc); bb_push(&fr, cb, 4);
    FILE *out = fopen(out_path, "wb"); fwrite(fr.data, 1, fr.len, out); fclose(out);
    for (uint16_t c = 0; c < ncols; ++c) { free(bms[c]); free(ints[c]); free(strs[c]); free(slens[c]); }
    free(bms); free(hasn); free(nns); free(ints); free(strs); free(slens); free(payload.data); free(fr.data); free(raw);
    printf("{\"ok\":true}\n");
    return 0;
}

static int run_bench_naive(int size_mb) {
    uint32_t nrows = 400000u;
    size_t bmb = (nrows + 7u) / 8u;
    uint8_t *bm = (uint8_t *)calloc(bmb, 1);
    uint32_t nn = 0;
    for (uint32_t i = 0; i < nrows; ++i) if (i % 13u) { bm[i >> 3] |= (uint8_t)(1u << (i & 7u)); nn++; }
    ByteBuf payload = {0}; uint64_t uncomp = 0;
    { ByteBuf b = {0}; bb_push(&b, bm, bmb); for (uint32_t i = 0; i < nn; ++i) { uint8_t x[8]; wr_u64(x, 1000000ULL + (uint64_t)i * 7ULL); bb_push(&b, x, 8); }
      uncomp += (uint64_t)nn * 8; uint8_t ch[7] = {0, 0, 1, 0, 0, 0, 0}; wr_u32(ch + 3, (uint32_t)b.len); bb_push(&payload, ch, 7); bb_push(&payload, b.data, b.len); free(b.data); }
    { ByteBuf b = {0}; uint64_t *v = (uint64_t *)malloc(nrows * sizeof(uint64_t)); for (uint32_t i = 0; i < nrows; ++i) v[i] = (i * 17u) % 4096u;
      bb_u8(&b, 12); uint8_t x[8]; wr_u64(x, 500); bb_push(&b, x, 8); enc_rle_bp(&b, v, nrows, 12); free(v);
      uncomp += (uint64_t)nrows * 8; uint8_t ch[7] = {0, 1, 0, 0, 0, 0, 0}; wr_u32(ch + 3, (uint32_t)b.len); bb_push(&payload, ch, 7); bb_push(&payload, b.data, b.len); free(b.data); }
    { ByteBuf b = {0}; for (uint32_t i = 0; i < nrows; ++i) bb_uleb(&b, zz_enc(i ? ((i & 1u) ? 3 : -1) : 1000));
      uncomp += (uint64_t)nrows * 8; uint8_t ch[7] = {0, 2, 0, 0, 0, 0, 0}; wr_u32(ch + 3, (uint32_t)b.len); bb_push(&payload, ch, 7); bb_push(&payload, b.data, b.len); free(b.data); }
    const char *d[] = {
        "svc_alpha_us_east_01_primary_worker",
        "svc_beta_eu_west_02_standby_worker",
        "svc_gamma_ap_south_03_edge_cache_n",
        "svc_delta_us_west_04_ingest_shard_",
        "svc_epsilon_eu_cent_05_index_compa",
        "svc_zeta_ap_east_06_query_router_n",
        "svc_eta_sa_east_07_storage_replica",
        "svc_theta_me_cent_08_telemetry_snk"
    };
    for (int sc = 0; sc < 3; ++sc) {
        ByteBuf b = {0};
        bb_uleb(&b, 8); for (int i = 0; i < 8; ++i) { bb_uleb(&b, strlen(d[i])); bb_push(&b, d[i], strlen(d[i])); }
        bb_u8(&b, 3); uint64_t *ix = (uint64_t *)malloc(nrows * sizeof(uint64_t));
        for (uint32_t i = 0; i < nrows; ++i) { ix[i] = (i * (5u + (uint32_t)sc) + (i >> 3)) & 7u; uncomp += strlen(d[ix[i]]); }
        enc_rle_bp(&b, ix, nrows, 3); free(ix); uint8_t ch[7] = {1, 3, 0, 0, 0, 0, 0}; wr_u32(ch + 3, (uint32_t)b.len); bb_push(&payload, ch, 7); bb_push(&payload, b.data, b.len); free(b.data);
    }
    free(bm);
    ByteBuf fr = {0}; uint8_t fh[20]; memcpy(fh, "CFR1", 4); fh[4] = 1; fh[5] = 1;
    wr_u16(fh + 6, 6); wr_u32(fh + 8, nrows); wr_u32(fh + 12, (uint32_t)uncomp); wr_u32(fh + 16, (uint32_t)payload.len);
    bb_push(&fr, fh, 20); bb_push(&fr, payload.data, payload.len);
    uint32_t crc = calc_crc32(fr.data, fr.len); uint8_t cb[4]; wr_u32(cb, crc); bb_push(&fr, cb, 4); free(payload.data);

    size_t target = (size_t)size_mb * 1024u * 1024u;
    int reps = (int)((target + fr.len - 1u) / fr.len); if (reps < 1) reps = 1;
    struct timespec t0, t1; clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t ck = 0;
    for (int i = 0; i < reps; ++i) decode_naive(fr.data, fr.len, NULL, true, &ck);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mb = ((double)fr.len * (double)reps) / (1024.0 * 1024.0);
    struct rusage ru; getrusage(RUSAGE_SELF, &ru);
    printf("{\"bytes\":%zu,\"reps\":%d,\"seconds\":%.6f,\"mb_per_sec\":%.2f,\"max_rss\":%ld,\"checksum\":\"%016" PRIx64 "\"}\n",
           fr.len * (size_t)reps, reps, sec, sec > 0 ? mb / sec : 0.0, ru.ru_maxrss, ck);
    free(fr.data);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) return 1;
    if (strcmp(argv[1], "encode") == 0 && argc == 4) return encode_naive(argv[2], argv[3]);
    if (strcmp(argv[1], "decode") == 0 && (argc == 3 || argc == 5)) {
        size_t len = 0; uint8_t *buf = read_all(argv[2], &len);
        if (!buf) return 1;
        int rc = decode_naive(buf, len, argc == 5 ? argv[4] : NULL, false, NULL);
        free(buf);
        return rc;
    }
    if (strcmp(argv[1], "bench") == 0) return run_bench_naive(argc >= 3 ? atoi(argv[2]) : 16);
    return 1;
}
