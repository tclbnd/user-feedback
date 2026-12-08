#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define TAG_INT64 1
#define TAG_BYTES 2
#define TAG_UTF8  3
#define TAG_LIST  4
#define TAG_MAP   5

/* hard resource limits mandated by the RPK2 spec */
#define MAX_DEPTH      32u
#define MAX_FRAME_RAW  (4u * 1024u * 1024u)   /* 4 MiB per frame  */
#define MAX_TOTAL_RAW  (32u * 1024u * 1024u)  /* 32 MiB per file  */
#define MAX_FRAME_COMP (8u * 1024u * 1024u)   /* hard read cap    */
#define LZ_MAX_MATCH   18u
#define LZ_MAX_DIST    2048u
#define SMALL_MAP_KEYS 8u  /* linear duplicate scan below this, hash above */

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

static uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
}

static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF);
    p[3] = (uint8_t)((v >> 24) & 0xFF);
}

static uint32_t crc_tab[256];

static void crc32_init(void) {
    for (uint32_t i = 0; i < 256u; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc_tab[i] = c;
    }
}

static uint32_t crc32_feed(uint32_t crc, const uint8_t *data, size_t len) {
    crc = ~crc;
    for (size_t i = 0; i < len; ++i)
        crc = crc_tab[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
    return ~crc;
}

static uint32_t crc32_slow(const uint8_t *data, size_t len) {
    return crc32_feed(0, data, len);
}

static uint64_t fnv_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

static uint64_t fnv_u8(uint64_t h, uint8_t v) {
    return fnv_update(h, &v, 1);
}

static uint64_t fnv_u32(uint64_t h, uint32_t v) {
    uint8_t b[4];
    wr_u32(b, v);
    return fnv_update(h, b, 4);
}

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} Buf;

static int buf_reserve(Buf *b, size_t extra) {
    if (b->len + extra <= b->cap) return 0;
    size_t nc = b->cap ? b->cap * 2 : 1024;
    while (nc < b->len + extra) {
        if (nc > (SIZE_MAX >> 1)) return -1;
        nc *= 2;
    }
    uint8_t *p = (uint8_t *)realloc(b->data, nc);
    if (!p) return -1;
    b->data = p;
    b->cap = nc;
    return 0;
}

static int buf_push(Buf *b, const void *p, size_t n) {
    if (buf_reserve(b, n) != 0) return -1;
    memcpy(b->data + b->len, p, n);
    b->len += n;
    return 0;
}

static int buf_u8(Buf *b, uint8_t v) {
    return buf_push(b, &v, 1);
}

static int buf_leb(Buf *b, uint32_t v) {
    do {
        uint8_t byte = (uint8_t)(v & 0x7Fu);
        v >>= 7;
        if (v) byte |= 0x80u;
        if (buf_u8(b, byte) != 0) return -1;
    } while (v);
    return 0;
}

static int tlv_leaf(Buf *b, uint8_t tag, const void *val, uint32_t len) {
    if (buf_u8(b, tag) != 0) return -1;
    if (buf_leb(b, len) != 0) return -1;
    if (len && buf_push(b, val, len) != 0) return -1;
    return 0;
}

static int lz77_compress(const uint8_t *in, size_t len, Buf *out) {
    size_t pos = 0;
    size_t lit_start = 0;
    int head[4096];
    for (int i = 0; i < 4096; ++i) head[i] = -1;

    while (pos < len) {
        size_t best_len = 0;
        size_t best_dist = 0;
        if (pos + 3 <= len) {
            uint32_t h = (((uint32_t)in[pos] << 8) ^ ((uint32_t)in[pos + 1] << 4) ^ in[pos + 2]) & 4095u;
            int prev = head[h];
            head[h] = (int)pos;
            if (prev >= 0 && pos - (size_t)prev <= LZ_MAX_DIST) {
                size_t dist = pos - (size_t)prev;
                size_t ml = 0;
                size_t max_ml = len - pos;
                if (max_ml > LZ_MAX_MATCH) max_ml = LZ_MAX_MATCH;
                while (ml < max_ml && in[prev + ml] == in[pos + ml]) {
                    ml++;
                }
                if (ml >= 3) {
                    best_len = ml;
                    best_dist = dist;
                }
            }
        }
        if (best_len >= 3) {
            while (lit_start < pos) {
                size_t chunk = pos - lit_start;
                if (chunk > 128) chunk = 128;
                if (buf_u8(out, (uint8_t)(chunk - 1)) != 0) return -1;
                if (buf_push(out, in + lit_start, chunk) != 0) return -1;
                lit_start += chunk;
            }
            uint32_t d = (uint32_t)(best_dist - 1);
            uint8_t tag = (uint8_t)(0x80u | (((best_len - 3) & 0x0Fu) << 3) | ((d >> 8) & 0x07u));
            if (buf_u8(out, tag) != 0) return -1;
            if (buf_u8(out, (uint8_t)(d & 0xFFu)) != 0) return -1;
            pos += best_len;
            lit_start = pos;
        } else {
            pos++;
        }
    }
    while (lit_start < len) {
        size_t chunk = len - lit_start;
        if (chunk > 128) chunk = 128;
        if (buf_u8(out, (uint8_t)(chunk - 1)) != 0) return -1;
        if (buf_push(out, in + lit_start, chunk) != 0) return -1;
        lit_start += chunk;
    }
    return 0;
}

static uint64_t lcg(uint64_t *s) {
    *s = (*s) * 6364136223846793005ULL + 1442695040888963407ULL;
    return *s;
}

static int cmd_gen(const char *path, uint32_t frames, uint64_t seed) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    int rc = 0;
    Buf payload = {0};
    Buf wide = {0};
    Buf mbody = {0};
    Buf lbody = {0};
    Buf comp = {0};

    uint8_t hdr[16];
    memcpy(hdr, "RPK2", 4);
    wr_u16(hdr + 4, 2);
    wr_u16(hdr + 6, 0);
    wr_u32(hdr + 8, frames);
    crc32_init();
    wr_u32(hdr + 12, crc32_slow(hdr, 12));
    if (fwrite(hdr, 1, 16, fp) != 16) { rc = 1; goto gen_out; }

    uint64_t total_raw = 0;
    for (uint32_t f = 0; f < frames; ++f) {
        /* One wide map per frame to exercise large-map key uniqueness & lookup scaling */
        for (int k = 0; k < 5000; ++k) {
            char kb[32];
            int kn = snprintf(kb, sizeof(kb), "field_%04d_attr", k);
            if (tlv_leaf(&wide, TAG_UTF8, kb, (uint32_t)kn) != 0) { rc = 1; goto gen_fail; }
            uint8_t iv[8];
            uint64_t vv = ((uint64_t)f << 16) ^ (uint64_t)k;
            for (int i = 0; i < 8; ++i) iv[i] = (uint8_t)((vv >> (i * 8)) & 0xFFu);
            if (tlv_leaf(&wide, TAG_INT64, iv, 8) != 0) { rc = 1; goto gen_fail; }
        }
        if (wide.len > UINT32_MAX ||
            tlv_leaf(&payload, TAG_MAP, wide.data, (uint32_t)wide.len) != 0) {
            rc = 1; goto gen_fail;
        }
        free(wide.data); wide.data = NULL; wide.len = wide.cap = 0;

        for (int rec = 0; rec < 6800; ++rec) {
            if (tlv_leaf(&mbody, TAG_UTF8, "seq", 3) != 0) { rc = 1; goto gen_fail; }
            uint8_t iv[8];
            uint64_t v = ((uint64_t)f << 20) | (uint64_t)rec;
            for (int i = 0; i < 8; ++i) iv[i] = (uint8_t)((v >> (i * 8)) & 0xFFu);
            if (tlv_leaf(&mbody, TAG_INT64, iv, 8) != 0) { rc = 1; goto gen_fail; }

            if (tlv_leaf(&mbody, TAG_UTF8, "msg", 3) != 0) { rc = 1; goto gen_fail; }
            char msg[96];
            uint64_t r = lcg(&seed);
            int n = snprintf(msg, sizeof(msg),
                             "node-%04u-payload-AAAAAAAAAAAAAAAA-id-%04llu",
                             (unsigned)(rec % 64), (unsigned long long)(r % 997));
            if (tlv_leaf(&mbody, TAG_UTF8, msg, (uint32_t)n) != 0) { rc = 1; goto gen_fail; }

            if (tlv_leaf(&mbody, TAG_UTF8, "tags", 4) != 0) { rc = 1; goto gen_fail; }
            const char *t1 = "alpha";
            const char *t2 = "beta-00000000";
            if (tlv_leaf(&lbody, TAG_UTF8, t1, (uint32_t)strlen(t1)) != 0 ||
                tlv_leaf(&lbody, TAG_UTF8, t2, (uint32_t)strlen(t2)) != 0 ||
                tlv_leaf(&lbody, TAG_BYTES, iv, 8) != 0 ||
                tlv_leaf(&mbody, TAG_LIST, lbody.data, (uint32_t)lbody.len) != 0) {
                rc = 1; goto gen_fail;
            }
            free(lbody.data); lbody.data = NULL; lbody.len = lbody.cap = 0;

            if (mbody.len > UINT32_MAX ||
                tlv_leaf(&payload, TAG_MAP, mbody.data, (uint32_t)mbody.len) != 0) {
                rc = 1; goto gen_fail;
            }
            free(mbody.data); mbody.data = NULL; mbody.len = mbody.cap = 0;
        }
        uint8_t codec = (f % 5 == 0) ? 0 : 1;
        if (codec == 1) {
            if (lz77_compress(payload.data, payload.len, &comp) != 0) { rc = 1; goto gen_fail; }
        } else if (buf_push(&comp, payload.data, payload.len) != 0) {
            rc = 1; goto gen_fail;
        }
        if (payload.len > UINT32_MAX || comp.len > UINT32_MAX) { rc = 1; goto gen_fail; }
        uint8_t fhdr[16];
        wr_u32(fhdr + 0, (uint32_t)payload.len);
        wr_u32(fhdr + 4, (uint32_t)comp.len);
        fhdr[8] = codec;
        fhdr[9] = 0;
        wr_u16(fhdr + 10, 0);
        wr_u32(fhdr + 12, crc32_slow(payload.data, payload.len));
        if (fwrite(fhdr, 1, 16, fp) != 16 ||
            fwrite(comp.data, 1, comp.len, fp) != comp.len) {
            rc = 1; goto gen_fail;
        }
        total_raw += payload.len;
        free(payload.data); payload.data = NULL; payload.len = payload.cap = 0;
        free(comp.data); comp.data = NULL; comp.len = comp.cap = 0;
    }
    printf("{\"ok\":true,\"path\":\"%s\",\"frames\":%u,\"uncompressed_bytes\":%llu}\n",
           path, frames, (unsigned long long)total_raw);
gen_out:
    if (fclose(fp) != 0 && rc == 0) rc = 1;
    return rc;
gen_fail:
    free(wide.data);
    free(mbody.data);
    free(lbody.data);
    free(comp.data);
    free(payload.data);
    fclose(fp);
    return rc;
}

/* ---- LZ77 decompressor: fully bounds-checked, overlap-safe ------------- */
static int lz77_decompress(const uint8_t *in, size_t in_len,
                           uint8_t *out, size_t raw_len) {
    size_t ip = 0;
    size_t op = 0;
    while (ip < in_len) {
        uint8_t tag = in[ip++];
        if (tag < 0x80u) {
            size_t lit = (size_t)(tag & 0x7Fu) + 1u;
            if (ip + lit > in_len || op + lit > raw_len) return -1;
            memcpy(out + op, in + ip, lit);
            ip += lit;
            op += lit;
        } else {
            if (ip >= in_len) return -1;
            uint8_t dlo = in[ip++];
            size_t mlen = (size_t)((tag >> 3) & 0x0Fu) + 3u;
            size_t dist = (size_t)((((uint32_t)(tag & 0x07u)) << 8) | dlo) + 1u;
            /* D must point inside already-emitted output; fit must stay in frame */
            if (dist > op || op + mlen > raw_len) return -1;
            /* byte-wise copy: correct and UB-free even when dist < mlen */
            for (size_t i = 0; i < mlen; ++i)
                out[op + i] = out[op - dist + i];
            op += mlen;
        }
    }
    /* exact consumption of both streams is mandatory */
    return (op == raw_len) ? 0 : -1;
}

/* ---- strict canonical unsigned LEB128 (u32, at most 5 bytes) ----------- */
static int read_leb(const uint8_t *p, uint32_t limit, uint32_t *pos,
                    uint32_t *out_val) {
    uint32_t v = 0;
    for (unsigned i = 0; i < 5u; ++i) {
        if (*pos >= limit) return -1;
        uint8_t b = p[(*pos)++];
        if (i == 4u) {
            /* 5th byte: continuation forbidden, high 4 bits must be zero */
            if (b & 0x80u) return -1;
            if (b & 0xF0u) return -1;
            v |= (uint32_t)b << 28;
            break;
        }
        v |= (uint32_t)(b & 0x7Fu) << (i * 7u);
        if ((b & 0x80u) == 0) {
            /* in a minimal multi-byte encoding the last byte must be nonzero */
            if (i > 0 && (b & 0x7Fu) == 0) return -1;
            break;
        }
    }
    *out_val = v;
    return 0;
}

/* ---- strict RFC 3629 UTF-8 validation ---------------------------------- */
static int utf8_valid(const uint8_t *s, uint32_t n) {
    uint32_t i = 0;
    while (i < n) {
        uint8_t c = s[i++];
        uint32_t cp;
        unsigned need;
        if (c < 0x80u) {
            continue;
        } else if ((c & 0xE0u) == 0xC0u) {
            need = 1;
            cp = c & 0x1Fu;
            if (cp < 2u) return -1;                         /* overlong */
        } else if ((c & 0xF0u) == 0xE0u) {
            need = 2;
            cp = c & 0x0Fu;
        } else if ((c & 0xF8u) == 0xF0u) {
            need = 3;
            cp = c & 0x07u;
            if (cp > 4u) return -1;                         /* > U+10FFFF */
        } else {
            return -1;                                      /* bad lead byte */
        }
        if (i + need > n) return -1;
        for (unsigned k = 0; k < need; ++k) {
            uint8_t cc = s[i++];
            if ((cc & 0xC0u) != 0x80u) return -1;
            cp = (cp << 6) | (cc & 0x3Fu);
        }
        if (need == 2) {
            if (cp < 0x800u) return -1;                     /* overlong */
            if (cp >= 0xD800u && cp <= 0xDFFFu) return -1;  /* surrogate */
        } else if (need == 3) {
            if (cp < 0x10000u) return -1;                   /* overlong */
        }
    }
    return 0;
}

/* ---- streaming TLV parser (no per-node heap, bounded depth) ------------ */
typedef struct {
    uint32_t len;
    uint32_t off;   /* key span inside the frame buffer */
    uint32_t hash;
} Key;

typedef struct {
    uint8_t  tag;
    uint32_t nchild;
    uint32_t end;
    Key      *keys;
    uint32_t  nkeys;
    uint32_t  kcap;
    uint32_t *htab;   /* open-addressing indices into keys[] */
    uint32_t *hgen;   /* per-slot generation tag */
    uint32_t  hcap;   /* power of two */
    uint32_t  gen;
} Level;

typedef struct {
    Level    st[MAX_DEPTH + 1u];
    unsigned nlev;
    uint64_t digest;
    uint64_t nodes;
} TlvState;

static void tl_cleanup(TlvState *s) {
    for (unsigned i = 0; i <= MAX_DEPTH; ++i) {
        free(s->st[i].keys);
        free(s->st[i].htab);
        free(s->st[i].hgen);
        s->st[i].keys = NULL;
        s->st[i].htab = NULL;
        s->st[i].hgen = NULL;
        s->st[i].kcap = s->st[i].hcap = 0;
        s->st[i].nkeys = 0;
        s->st[i].gen = 0;
    }
    s->nlev = 0;
}

static uint32_t key_hash(const uint8_t *p, uint32_t n) {
    uint32_t h = 0x811c9dc5u;
    while (n--) {
        h ^= *p++;
        h *= 0x01000193u;
    }
    return h;
}

/* returns 0 inserted, 1 duplicate, -1 allocation failure */
static int ht_upsert(Level *lv, const Key *k, const uint8_t *base) {
    if (!lv->htab || (lv->nkeys + 1u) * 10u >= lv->hcap * 7u) {
        uint32_t nc = lv->hcap ? lv->hcap << 1 : 64u;
        uint32_t *nt = (uint32_t *)calloc(nc, sizeof(uint32_t));
        uint32_t *ng = (uint32_t *)calloc(nc, sizeof(uint32_t));
        if (!nt || !ng) { free(nt); free(ng); return -1; }
        if (lv->htab) {
            /* rehash existing table entries under the current generation */
            uint32_t g = lv->gen;
            for (uint32_t i = 0; i < lv->hcap; ++i) {
                if (lv->hgen[i] == g) {
                    uint32_t idx = lv->keys[lv->htab[i]].hash & (nc - 1u);
                    while (ng[idx] == g) idx = (idx + 1u) & (nc - 1u);
                    nt[idx] = lv->htab[i];
                    ng[idx] = g;
                }
            }
        } else {
            /* first hash table: migrate the keys held in the linear array */
            uint32_t g = lv->gen;
            for (uint32_t j = 0; j < lv->nkeys; ++j) {
                uint32_t idx = lv->keys[j].hash & (nc - 1u);
                while (ng[idx] == g) idx = (idx + 1u) & (nc - 1u);
                nt[idx] = j;
                ng[idx] = g;
            }
        }
        free(lv->htab);
        free(lv->hgen);
        lv->htab = nt;
        lv->hgen = ng;
        lv->hcap = nc;
    }
    uint32_t mask = lv->hcap - 1u;
    uint32_t idx = k->hash & mask;
    uint32_t g = lv->gen;
    while (lv->hgen[idx] == g) {
        const Key *old = &lv->keys[lv->htab[idx]];
        if (old->hash == k->hash && old->len == k->len &&
            memcmp(base + old->off, base + k->off, k->len) == 0) {
            return 1;
        }
        idx = (idx + 1u) & mask;
    }
    if (lv->nkeys >= lv->kcap) {
        uint32_t nc = lv->kcap ? lv->kcap << 1 : 16u;
        Key *nk = (Key *)realloc(lv->keys, nc * sizeof(Key));
        if (!nk) return -1;
        lv->keys = nk;
        lv->kcap = nc;
    }
    lv->keys[lv->nkeys] = *k;
    lv->htab[idx] = lv->nkeys;
    lv->hgen[idx] = g;
    lv->nkeys++;
    return 0;
}

/* returns 0 on success, otherwise the byte offset where parsing failed */
static uint32_t parse_tlv_frame(const uint8_t *buf, uint32_t len,
                                uint32_t frame_idx, TlvState *s) {
    s->digest = fnv_u8(s->digest, 0xF1u);
    s->digest = fnv_u32(s->digest, frame_idx);

    uint32_t pos = 0;
    int saw_node = 0;

    for (;;) {
        /* close every fully consumed open container */
        while (s->nlev > 0 && pos == s->st[s->nlev - 1u].end) {
            Level *lv = &s->st[s->nlev - 1u];
            if (lv->tag == TAG_MAP && (lv->nchild & 1u)) return pos;
            s->nlev--;
            /* reuse arrays for a later sibling; invalidate stale entries */
            lv->nchild = 0;
            lv->nkeys = 0;
            if (lv->gen == UINT32_MAX) {
                lv->gen = 1;
                if (lv->hgen) memset(lv->hgen, 0, lv->hcap * sizeof(uint32_t));
            } else {
                lv->gen++;
            }
        }
        if (pos >= len) {
            if (s->nlev != 0) return pos;      /* unterminated container */
            if (!saw_node) return 0;           /* empty frame is invalid */
            return 0;
        }
        saw_node = 1;

        uint8_t tag = buf[pos];
        uint32_t tag_pos = pos;
        pos++;
        uint32_t vlen;
        if (read_leb(buf, len, &pos, &vlen) != 0) return tag_pos;

        /* 64-bit-safe end check: no u32 wraparound possible */
        if ((uint64_t)pos + (uint64_t)vlen > (uint64_t)len) return tag_pos;
        uint32_t end = pos + vlen;

        if (tag < TAG_INT64 || tag > TAG_MAP) return tag_pos;
        if (tag == TAG_INT64 && vlen != 8u) return tag_pos;

        /* this node sits at depth nlev+1, which must not exceed MAX_DEPTH */
        if (s->nlev + 1u > MAX_DEPTH) return tag_pos;

        s->nodes++;
        uint8_t depth = (uint8_t)(s->nlev + 1u);
        s->digest = fnv_u8(s->digest, tag);
        s->digest = fnv_u8(s->digest, depth);
        s->digest = fnv_u32(s->digest, vlen);

        if (tag == TAG_LIST || tag == TAG_MAP) {
            /* current open depth is nlev; this node is depth nlev+1.
               Reject only depth 33, i.e. opening a container when depth 32
               is already the active level (nlev == MAX_DEPTH). */
            if (s->nlev >= MAX_DEPTH) return tag_pos;
            Level *par0 = s->nlev > 0 ? &s->st[s->nlev - 1u] : NULL;
            if (par0) {
                /* a container can only be a MAP value, never a key */
                if (par0->tag == TAG_MAP && (par0->nchild & 1u) == 0)
                    return tag_pos;
                par0->nchild++;
            }
            Level *lv = &s->st[s->nlev];
            /* fully (re)initialize: this stack slot may hold stale state from
               a sibling container that was popped earlier in the same frame */
            lv->tag = tag;
            lv->nchild = 0;
            lv->nkeys = 0;
            lv->end = end;
            if (lv->gen == 0) lv->gen = 1;
            s->nlev++;
            /* children begin at current pos */
        } else {
            /* leaf: validate, hash the raw value, then register as a child */
            if (tag == TAG_UTF8 && utf8_valid(buf + pos, vlen) != 0)
                return tag_pos;
            if (vlen) s->digest = fnv_update(s->digest, buf + pos, vlen);

            Level *par = s->nlev > 0 ? &s->st[s->nlev - 1u] : NULL;
            if (par) {
                if (par->tag == TAG_MAP && (par->nchild & 1u) == 0) {
                    /* even slot of a MAP: the key must be a UTF8_STR leaf */
                    if (tag != TAG_UTF8) return tag_pos;
                    Key k;
                    k.len = vlen;
                    k.off = pos;
                    k.hash = key_hash(buf + pos, vlen);
                    int dup;
                    if (par->nkeys < SMALL_MAP_KEYS && !par->htab) {
                        dup = 0;
                        for (uint32_t i = 0; i < par->nkeys; ++i) {
                            Key *o = &par->keys[i];
                            if (o->hash == k.hash && o->len == k.len &&
                                memcmp(buf + o->off, buf + k.off, k.len) == 0) {
                                dup = 1;
                                break;
                            }
                        }
                        if (!dup) {
                            if (par->nkeys >= par->kcap) {
                                uint32_t nc = par->kcap ? par->kcap << 1 : 16u;
                                Key *nk = (Key *)realloc(par->keys, nc * sizeof(Key));
                                if (!nk) return tag_pos;
                                par->keys = nk;
                                par->kcap = nc;
                            }
                            par->keys[par->nkeys++] = k;
                        }
                    } else {
                        dup = ht_upsert(par, &k, buf);
                        if (dup < 0) return tag_pos;
                    }
                    if (dup) return tag_pos;                /* duplicate key */
                }
                par->nchild++;
            }
            pos = end;
        }
    }
}

static void print_fail(const char *err, size_t off) {
    printf("{\"ok\":false,\"error\":\"%s\",\"offset\":%zu}\n", err, off);
}

static int cmd_decode(const char *path, int bench_mode) {
    double t0 = now_sec();
    crc32_init();

    FILE *fp = fopen(path, "rb");
    if (!fp) { print_fail("IO_ERROR", 0); return 1; }

    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); print_fail("IO_ERROR", 0); return 1; }
    long fsz_l = ftell(fp);
    if (fsz_l < 0) { fclose(fp); print_fail("IO_ERROR", 0); return 1; }
    rewind(fp);
    size_t fsz = (size_t)fsz_l;
    if (fsz < 16) { fclose(fp); print_fail("TRUNCATED", 0); return 1; }

    uint8_t hdr[16];
    if (fread(hdr, 1, 16, fp) != 16) { fclose(fp); print_fail("TRUNCATED", 0); return 1; }
    if (memcmp(hdr, "RPK2", 4) != 0 || rd_u16(hdr + 4) != 2) {
        fclose(fp); print_fail("BAD_HEADER", 0); return 1;
    }
    if (rd_u16(hdr + 6) != 0) { fclose(fp); print_fail("BAD_HEADER_FLAGS", 6); return 1; }
    if (crc32_slow(hdr, 12) != rd_u32(hdr + 12)) {
        fclose(fp); print_fail("BAD_HEADER_CRC", 16); return 1;
    }
    uint32_t frames = rd_u32(hdr + 8);

    uint8_t *comp_buf = NULL;
    size_t   comp_cap = 0;
    uint8_t *raw_buf  = NULL;
    size_t   raw_cap  = 0;
    uint64_t  total_raw = 0;
    TlvState  ts;
    memset(&ts, 0, sizeof(ts));
    ts.digest = 0xcbf29ce484222325ULL;   /* FNV-1a 64 offset basis */
    ts.nodes = 0;
    int rc = 1;
    size_t off = 16;

    for (uint32_t f = 0; f < frames; ++f) {
        uint8_t fh[16];
        if (fread(fh, 1, 16, fp) != 16) { print_fail("TRUNCATED_FRAME", off); goto done; }
        uint32_t rlen  = rd_u32(fh + 0);
        uint32_t clen  = rd_u32(fh + 4);
        uint8_t  codec = fh[8];
        size_t   body_off = off + 16;
        off += 16;

        if (rlen > MAX_FRAME_RAW) { print_fail("FRAME_TOO_LARGE", body_off); goto done; }
        if (total_raw + (uint64_t)rlen > MAX_TOTAL_RAW) {
            print_fail("TOTAL_TOO_LARGE", body_off); goto done;
        }
        if (fh[9] != 0 || rd_u16(fh + 10) != 0) {
            print_fail("BAD_FRAME_FLAGS", body_off + 8); goto done;
        }
        if (codec > 1) { print_fail("BAD_CODEC", body_off + 8); goto done; }
        if (clen > MAX_FRAME_COMP) { print_fail("COMP_TOO_LARGE", body_off + 4); goto done; }
        if (off + (size_t)clen > fsz) { print_fail("TRUNCATED_BODY", off); goto done; }
        /* Expansion bombs are contained structurally: raw_len is capped at
           MAX_FRAME_RAW (4 MiB), the running total at MAX_TOTAL_RAW (32 MiB),
           and lz77_decompress bounds-checks every write against raw_len. */
        if (codec == 0 && clen != rlen) {
            print_fail("BAD_RAW_LEN", body_off + 4); goto done;
        }

        if (comp_cap < (size_t)clen + 1u) {
            uint8_t *p = (uint8_t *)realloc(comp_buf, (size_t)clen + 1u);
            if (!p) { print_fail("IO_ERROR", body_off); goto done; }
            comp_buf = p;
            comp_cap = (size_t)clen + 1u;
        }
        if (fread(comp_buf, 1, clen, fp) != clen) {
            print_fail("TRUNCATED_BODY", off); goto done;
        }
        off += clen;

        if (raw_cap < (size_t)rlen + 1u) {
            uint8_t *p = (uint8_t *)realloc(raw_buf, (size_t)rlen + 1u);
            if (!p) { print_fail("IO_ERROR", body_off); goto done; }
            raw_buf = p;
            raw_cap = (size_t)rlen + 1u;
        }

        if (codec == 0) {
            memcpy(raw_buf, comp_buf, clen);
        } else if (lz77_decompress(comp_buf, clen, raw_buf, rlen) != 0) {
            print_fail("BAD_LZ77", body_off); goto done;
        }

        if (crc32_slow(raw_buf, rlen) != rd_u32(fh + 12)) {
            print_fail("BAD_PAYLOAD_CRC", body_off + 12); goto done;
        }

        /* each frame must contain at least one top-level node */
        if (rlen == 0) { print_fail("BAD_TLV", body_off); goto done; }
        uint64_t nodes_before = ts.nodes;
        tl_cleanup(&ts);
        uint32_t bad = parse_tlv_frame(raw_buf, rlen, f, &ts);
        if (bad != 0 || ts.nodes == nodes_before) {
            print_fail("BAD_TLV", (size_t)body_off + 16u + bad);
            goto done;
        }
        total_raw += rlen;
    }

    /* the file must end exactly where the last frame ended */
    if (off != fsz) { print_fail("TRAILING_BYTES", off); goto done; }

    {
        double sec = now_sec() - t0;
        uint64_t rss = get_max_rss();
        if (bench_mode) {
            double mb_s = sec > 0.0 ?
                ((double)total_raw / (1024.0 * 1024.0)) / sec : 0.0;
            printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"uncompressed_bytes\":%llu,"
                   "\"digest\":\"%016llx\",\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
                   frames, (unsigned long long)ts.nodes, (unsigned long long)total_raw,
                   (unsigned long long)ts.digest, sec, mb_s, (unsigned long long)rss);
        } else {
            printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"uncompressed_bytes\":%llu,"
                   "\"digest\":\"%016llx\",\"seconds\":%.4f,\"max_rss\":%llu}\n",
                   frames, (unsigned long long)ts.nodes, (unsigned long long)total_raw,
                   (unsigned long long)ts.digest, sec, (unsigned long long)rss);
        }
    }
    rc = 0;
done:
    tl_cleanup(&ts);
    free(comp_buf);
    free(raw_buf);
    fclose(fp);
    return rc;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: rpccodec <gen|decode|bench> ...\n");
        return 2;
    }
    if (strcmp(argv[1], "gen") == 0) {
        if (argc != 5) return 2;
        uint32_t frames = (uint32_t)strtoul(argv[3], NULL, 10);
        uint64_t seed = (uint64_t)strtoull(argv[4], NULL, 10);
        return cmd_gen(argv[2], frames, seed);
    }
    if (strcmp(argv[1], "decode") == 0) {
        if (argc != 3) return 2;
        return cmd_decode(argv[2], 0);
    }
    if (strcmp(argv[1], "bench") == 0) {
        const char *tmp = "bench_tmp.rpk";
        if (cmd_gen(tmp, 28, 20261208ULL) != 0) return 1;
        int rc = cmd_decode(tmp, 1);
        remove(tmp);
        return rc;
    }
    return 2;
}
