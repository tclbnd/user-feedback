#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define ZDATA_RAW_MAX     ((uint32_t)4U * 1024U * 1024U)   /* 4 MiB per section  */
#define ZDATA_COMP_MAX    ((uint32_t)8U * 1024U * 1024U)   /* 8 MiB per section  */
#define ZDATA_TOTAL_MAX   ((uint64_t)64U * 1024U * 1024U)  /* 64 MiB cumulative  */
#define COUNT_MAX         65536U
#define BODY_SIZE_MAX     ((uint32_t)4U * 1024U * 1024U)
#define LZ_DIST_MAX       32768U
#define FNV_OFFSET_BASIS  0xcbf29ce484222325ULL
#define FNV_PRIME         0x100000001b3ULL

/* ------------------------------- CRC32 (IEEE) ----------------------------- */

static uint32_t crc32_table[256];

static void crc32_init(void) {
    for (uint32_t i = 0; i < 256U; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320U & (0U - (c & 1U)));
        crc32_table[i] = c;
    }
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++)
        crc = crc32_table[(crc ^ d[i]) & 0xFFU] ^ (crc >> 8);
    return crc;
}

static uint32_t crc32_buf(const uint8_t *d, size_t n) {
    return crc32_update(0xFFFFFFFFU, d, n) ^ 0xFFFFFFFFU;
}

/*
 * One sequential pass advancing both the running (un-finalized) CRC32 state
 * and the FNV-1a state. Their loop-carried dependency chains are independent,
 * so the out-of-order core overlaps table-lookup latency with the 64-bit
 * multiply; the byte stream is read only once.
 */
static void crc32_fnv_update(const uint8_t *d, size_t n,
                            uint32_t *crc_state, uint64_t *fnv_state) {
    uint32_t crc = *crc_state;
    uint64_t h = *fnv_state;
    for (size_t i = 0; i < n; i++) {
        uint8_t b = d[i];
        crc = crc32_table[(crc ^ b) & 0xFFU] ^ (crc >> 8);
        h ^= (uint64_t)b;
        h *= FNV_PRIME;
    }
    *crc_state = crc;
    *fnv_state = h;
}

/* -------------------------------- FNV-1a 64 ------------------------------- */

static uint64_t fnv1a_update(uint64_t h, const uint8_t *b, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)b[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* --------------------------- little-endian loads -------------------------- */

static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFU);
    p[1] = (uint8_t)((v >> 8) & 0xFFU);
    p[2] = (uint8_t)((v >> 16) & 0xFFU);
    p[3] = (uint8_t)((v >> 24) & 0xFFU);
}

/* ----------------------- bounded cursor + strict ULEB ---------------------- */

typedef struct {
    const uint8_t *p;
    size_t len;
    size_t pos;
} Rd;

/*
 * Strict canonical unsigned 32-bit LEB128.
 *  - at most 5 bytes; exhaustion mid-encoding -> BAD_LEB128
 *  - 5th byte may not carry a continuation bit and must be <= 0x0F
 *    (anything wider than 32 bits -> BAD_LEB128)
 *  - multi-byte encodings must be shortest: the terminating byte's payload
 *    must be non-zero (rejects e.g. 80 00) -> NON_CANONICAL
 * Returns NULL on success, otherwise a static error code.
 */
static const char *leb_u32(Rd *r, uint32_t *out) {
    uint32_t v = 0;
    for (unsigned i = 0; i < 5U; i++) {
        if (r->pos >= r->len) return "BAD_LEB128";
        uint8_t b = r->p[r->pos++];
        if (i == 4U) {
            if ((b & 0x80U) != 0) return "BAD_LEB128";
            if (b > 0x0FU) return "BAD_LEB128";
            v |= (uint32_t)(b & 0x0FU) << 28;
            *out = v;
            return NULL;
        }
        v |= (uint32_t)(b & 0x7FU) << (7U * i);
        if ((b & 0x80U) == 0U) {
            if (i != 0U && (b & 0x7FU) == 0U) return "NON_CANONICAL";
            *out = v;
            return NULL;
        }
    }
    return "BAD_LEB128";
}

static const uint8_t *rd_take(Rd *r, size_t n) {
    if (n > r->len - r->pos) return NULL;
    const uint8_t *q = r->p + r->pos;
    r->pos += n;
    return q;
}

static int rd_u8(Rd *r, uint8_t *out) {
    const uint8_t *q = rd_take(r, 1);
    if (q == NULL) return -1;
    *out = *q;
    return 0;
}

/* ---------------------- strict RFC 3629 UTF-8 validation ------------------ */

static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80U) { i++; continue; }
        unsigned extra;
        uint32_t cp;
        uint32_t min_cp;
        if ((c & 0xE0U) == 0xC0U) {
            extra = 1; cp = c & 0x1FU; min_cp = 0x80U;          /* rejects C0/C1 overlong */
        } else if ((c & 0xF0U) == 0xE0U) {
            extra = 2; cp = c & 0x0FU; min_cp = 0x800U;
        } else if ((c & 0xF8U) == 0xF0U) {
            extra = 3; cp = c & 0x07U; min_cp = 0x10000U;
        } else {
            return 0;                                             /* stray continuation / 0xF8+ */
        }
        if (i + (size_t)extra >= n) return 0;                   /* truncated sequence */
        for (unsigned k = 1; k <= extra; k++) {
            uint8_t d = s[i + k];
            if ((d & 0xC0U) != 0x80U) return 0;
            cp = (cp << 6) | (uint32_t)(d & 0x3FU);
        }
        if (cp < min_cp) return 0;                               /* overlong encoding */
        if (cp > 0x10FFFFU) return 0;                            /* above Unicode max */
        if (cp >= 0xD800U && cp <= 0xDFFFU) return 0;            /* UTF-16 surrogates */
        i += 1U + (size_t)extra;
    }
    return 1;
}

/* ----------------------- exact-byte export name set ----------------------- */

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
    size_t mask;
} Arena;

static int arena_push(Arena *a, const uint8_t *p, size_t n) {
    if (n > a->cap - a->len) {
        size_t nc = a->cap ? a->cap : 256U;
        while (nc < a->len + n) nc <<= 1;
        uint8_t *nd = realloc(a->data, nc);
        if (nd == NULL) return -1;
        a->data = nd;
        a->cap = nc;
    }
    memcpy(a->data + a->len, p, n);
    a->len += n;
    return 0;
}

typedef struct {
    uint32_t hash;
    uint32_t off;
    uint16_t nlen;
} NSlot;

typedef struct {
    NSlot *tab;
    size_t cap;
    Arena arena;
} NameSet;

static void names_init(NameSet *s) {
    memset(s, 0, sizeof(*s));
}

static void names_free(NameSet *s) {
    free(s->tab);
    free(s->arena.data);
    memset(s, 0, sizeof(*s));
}

/* Pre-size the open-addressing table for at most count names (load <= ~0.5). */
static int names_reserve(NameSet *s, uint32_t count) {
    size_t cap = 16U;
    while (cap < (size_t)count * 2U) cap <<= 1;
    s->tab = calloc(cap, sizeof(NSlot));
    if (s->tab == NULL) return -1;
    s->cap = cap;
    s->arena.mask = cap - 1U;
    return 0;
}

/* Returns 0 = inserted, 1 = duplicate, -1 = out of memory. */
static int names_add(NameSet *s, const uint8_t *name, uint32_t nlen) {
    if (s->tab == NULL) {
        if (names_reserve(s, 16U) != 0) return -1;
    }
    uint64_t h = fnv1a_update(FNV_OFFSET_BASIS, name, nlen);
    uint32_t hh = (uint32_t)(h >> 32) ^ (uint32_t)h;
    size_t i = (size_t)hh & s->arena.mask;
    while (s->tab[i].nlen != 0) {
        const NSlot *e = &s->tab[i];
        if ((uint32_t)e->nlen == nlen && e->hash == hh &&
            memcmp(s->arena.data + e->off, name, nlen) == 0)
            return 1;
        i = (i + 1U) & s->arena.mask;
    }
    uint32_t off = (uint32_t)s->arena.len;
    if (arena_push(&s->arena, name, nlen) != 0) return -1;
    s->tab[i].hash = hh;
    s->tab[i].off = off;
    s->tab[i].nlen = (uint16_t)nlen;
    return 0;
}

typedef struct {
    uint32_t types;
    uint32_t funcs;
    uint32_t exports;
    uint64_t zdata_bytes;
    uint64_t digest;
} VerifyResult;

typedef struct {
    uint32_t n_types;
    uint32_t n_funcs;
    uint32_t n_mems;
    uint32_t n_exports;
    uint64_t zbytes;
    uint64_t digest;
    int std_last;        /* highest accepted standard section id; 0 = none yet */
    int code_seen;
    NameSet names;
    uint8_t *zraw;       /* decompressed payload of the current zdata section */
    size_t zraw_len;
    uint32_t z_crc;      /* expected CRC32 of the current zdata payload */
} Mod;

static int is_value_type(uint8_t vt) {
    return vt == 0x7FU || vt == 0x7EU || vt == 0x7DU || vt == 0x7CU;
}

/* ----------------------------- Type section ------------------------------ */

static const char *parse_type(Rd *r, Mod *m) {
    uint32_t count;
    const char *e = leb_u32(r, &count);
    if (e != NULL) return e;
    if (count > COUNT_MAX) return "BAD_TYPE";
    for (uint32_t i = 0; i < count; i++) {
        uint8_t marker;
        if (rd_u8(r, &marker) != 0 || marker != 0x60U) return "BAD_TYPE";
        uint32_t nparam;
        e = leb_u32(r, &nparam);
        if (e != NULL) return e;
        for (uint32_t j = 0; j < nparam; j++) {
            uint8_t vt;
            if (rd_u8(r, &vt) != 0 || !is_value_type(vt)) return "BAD_TYPE";
        }
        uint32_t nresult;
        e = leb_u32(r, &nresult);
        if (e != NULL) return e;
        for (uint32_t j = 0; j < nresult; j++) {
            uint8_t vt;
            if (rd_u8(r, &vt) != 0 || !is_value_type(vt)) return "BAD_TYPE";
        }
    }
    if (r->pos != r->len) return "BAD_SECTION";
    m->n_types = count;
    return NULL;
}

/* --------------------------- Function section ----------------------------- */

static const char *parse_function(Rd *r, Mod *m) {
    uint32_t count;
    const char *e = leb_u32(r, &count);
    if (e != NULL) return e;
    if (count > COUNT_MAX) return "BAD_INDEX";
    for (uint32_t i = 0; i < count; i++) {
        uint32_t type_idx;
        e = leb_u32(r, &type_idx);
        if (e != NULL) return e;
        if (type_idx >= m->n_types) return "BAD_INDEX";
    }
    if (r->pos != r->len) return "BAD_SECTION";
    m->n_funcs = count;
    return NULL;
}

/* ---------------------------- Memory section ------------------------------ */

static const char *parse_memory(Rd *r, Mod *m) {
    uint32_t count;
    const char *e = leb_u32(r, &count);
    if (e != NULL) return e;
    if (count > 1U) return "BAD_LIMITS";
    if (count == 1U) {
        uint8_t flags;
        if (rd_u8(r, &flags) != 0) return "BAD_LIMITS";
        if (flags != 0x00U && flags != 0x01U) return "BAD_LIMITS";
        uint32_t min_pages;
        e = leb_u32(r, &min_pages);
        if (e != NULL) return e;
        if (min_pages > 65536U) return "BAD_LIMITS";
        if (flags == 0x01U) {
            uint32_t max_pages;
            e = leb_u32(r, &max_pages);
            if (e != NULL) return e;
            if (min_pages > max_pages || max_pages > 65536U) return "BAD_LIMITS";
        }
    }
    if (r->pos != r->len) return "BAD_SECTION";
    m->n_mems = count;
    return NULL;
}

/* ---------------------------- Export section ------------------------------ */

static const char *parse_export(Rd *r, Mod *m) {
    uint32_t count;
    const char *e = leb_u32(r, &count);
    if (e != NULL) return e;
    if (count > COUNT_MAX) return "BAD_EXPORT";
    if (count != 0U && names_reserve(&m->names, count) != 0) return "IO_ERROR";
    for (uint32_t i = 0; i < count; i++) {
        uint32_t nlen;
        e = leb_u32(r, &nlen);
        if (e != NULL) return e;
        if (nlen < 1U || nlen > 255U) return "BAD_EXPORT";
        const uint8_t *name = rd_take(r, nlen);
        if (name == NULL || !utf8_valid(name, nlen)) return "BAD_EXPORT";
        uint8_t kind;
        if (rd_u8(r, &kind) != 0) return "BAD_EXPORT";
        if (kind != 0x00U && kind != 0x02U) return "BAD_EXPORT";
        uint32_t idx;
        e = leb_u32(r, &idx);
        if (e != NULL) return e;

        int dup = names_add(&m->names, name, nlen);
        if (dup < 0) return "IO_ERROR";
        if (dup > 0) return "DUPLICATE_EXPORT";

        if (kind == 0x00U) {
            if (idx >= m->n_funcs) return "BAD_INDEX";
        } else {
            if (idx >= m->n_mems) return "BAD_INDEX";
        }
    }
    if (r->pos != r->len) return "BAD_SECTION";
    m->n_exports = count;
    return NULL;
}

/* ----------------------------- Code section ------------------------------- */

static const char *parse_code(Rd *r, Mod *m) {
    uint32_t body_count;
    const char *e = leb_u32(r, &body_count);
    if (e != NULL) return e;
    if (body_count != m->n_funcs) return "FUNC_BODY_MISMATCH";
    m->code_seen = 1;

    for (uint32_t i = 0; i < body_count; i++) {
        uint32_t body_size;
        e = leb_u32(r, &body_size);
        if (e != NULL) return e;
        if (body_size < 2U || body_size > BODY_SIZE_MAX) return "BAD_CODE";
        const uint8_t *body = rd_take(r, body_size);
        if (body == NULL) return "BAD_CODE";

        Rd br = { body, (size_t)body_size, 0 };
        uint32_t group_count;
        e = leb_u32(&br, &group_count);
        if (e != NULL) return "BAD_CODE";
        for (uint32_t g = 0; g < group_count; g++) {
            uint32_t local_count;
            e = leb_u32(&br, &local_count);
            if (e != NULL) return "BAD_CODE";
            uint8_t vt;
            if (rd_u8(&br, &vt) != 0 || !is_value_type(vt)) return "BAD_CODE";
        }
        /* At least one instruction byte must remain and the body ends with end (0x0B). */
        if (br.pos >= (size_t)body_size) return "BAD_CODE";
        if (body[body_size - 1U] != 0x0BU) return "BAD_CODE";
    }
    if (r->pos != r->len) return "BAD_SECTION";
    return NULL;
}

/* ------------------- Custom section + "zdata" LZ77 stream ----------------- */

static const char *parse_zdata(Rd *r, Mod *m, uint32_t nlen_at) {
    (void)nlen_at;
    const uint8_t *hdr = rd_take(r, 12);
    if (hdr == NULL) return "BAD_BITSTREAM";
    uint32_t raw_len = rd_le32(hdr);
    uint32_t comp_len = rd_le32(hdr + 4);
    uint32_t crc_expected = rd_le32(hdr + 8);

    /* Quotas are enforced before any decompression allocation. */
    if (raw_len > ZDATA_RAW_MAX || comp_len > ZDATA_COMP_MAX ||
        m->zbytes + (uint64_t)raw_len > ZDATA_TOTAL_MAX)
        return "BOMB_LIMIT";

    /* The comp_len token stream must reach exactly the section payload end. */
    if ((uint64_t)r->pos + (uint64_t)comp_len != (uint64_t)r->len)
        return "BAD_BITSTREAM";
    const uint8_t *in = r->p + r->pos;

    uint8_t *raw = malloc(raw_len != 0U ? (size_t)raw_len : 1U);
    if (raw == NULL) return "IO_ERROR";

    size_t ip = 0;
    size_t op = 0;
    const char *err = NULL;

    while (ip < (size_t)comp_len) {
        uint8_t tag = in[ip++];
        if (tag < 0x80U) {
            /* Literal run: length tag+1 in [1,128]. */
            size_t lit = (size_t)tag + 1U;
            if (lit > (size_t)comp_len - ip) { err = "BAD_BITSTREAM"; break; }
            if (lit > (size_t)raw_len - op) { err = "BAD_BITSTREAM"; break; }
            memcpy(raw + op, in + ip, lit);
            ip += lit;
            op += lit;
        } else {
            /* Back-reference: 2-byte big-endian distance, then mlen = (tag&0x7f)+3. */
            if ((size_t)comp_len - ip < 2U) { err = "BAD_BITSTREAM"; break; }
            uint32_t dist = ((uint32_t)in[ip] << 8) | (uint32_t)in[ip + 1];
            ip += 2U;
            uint32_t mlen = (uint32_t)(tag & 0x7FU) + 3U;
            if (dist < 1U || dist > LZ_DIST_MAX || (size_t)dist > op) {
                err = "BAD_BITSTREAM";
                break;
            }
            if ((size_t)mlen > (size_t)raw_len - op) {
                err = "BAD_BITSTREAM";
                break;
            }
            /*
             * Forward overlapping copy with step `dist`. Copying chunks of at
             * most `dist` bytes with memcpy reproduces byte-by-byte forward
             * semantics (dist < mlen overlap), while using wide fast copies.
             */
            size_t remain = (size_t)mlen;
            size_t d = (size_t)dist;
            while (remain > 0U) {
                size_t chunk = remain < d ? remain : d;
                memcpy(raw + op, raw + op - d, chunk);
                op += chunk;
                remain -= chunk;
            }
        }
    }

    if (err == NULL && (ip != (size_t)comp_len || op != (size_t)raw_len))
        err = "BAD_BITSTREAM";
    if (err != NULL) {
        free(raw);
        return err;
    }
    /* CRC verification and digest folding happen together in the driver. */
    m->zraw = raw;
    m->zraw_len = (size_t)raw_len;
    m->z_crc = crc_expected;
    return NULL;
}

static const char *parse_custom(Rd *r, Mod *m) {
    uint32_t nlen;
    const char *e = leb_u32(r, &nlen);
    if (e != NULL) return e;
    if (nlen < 1U || nlen > 255U) return "BAD_SECTION";
    const uint8_t *name = rd_take(r, nlen);
    if (name == NULL || !utf8_valid(name, nlen)) return "BAD_SECTION";
    if (nlen == 5U && memcmp(name, "zdata", 5) == 0)
        return parse_zdata(r, m, nlen);
    /* Any other custom section: name is valid; opaque remainder is skipped. */
    return NULL;
}

/* ------------------------------ file driver ------------------------------- */

static int verify_path(const char *path, VerifyResult *out, const char **err_code) {
    FILE *f = fopen(path, "rb");
    if (f == NULL) { *err_code = "IO_ERROR"; return 1; }
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); *err_code = "IO_ERROR"; return 1; }
    long sz_long = ftell(f);
    if (sz_long < 0) { fclose(f); *err_code = "IO_ERROR"; return 1; }
    if (fseek(f, 0, SEEK_SET) != 0) { fclose(f); *err_code = "IO_ERROR"; return 1; }
    if (sz_long < 8) { fclose(f); *err_code = "TRUNCATED"; return 1; }

    size_t sz = (size_t)sz_long;
    uint8_t *buf = malloc(sz);
    if (buf == NULL) { fclose(f); *err_code = "IO_ERROR"; return 1; }
    if (fread(buf, 1, sz, f) != sz) {
        free(buf);
        fclose(f);
        *err_code = "IO_ERROR";
        return 1;
    }
    fclose(f);

    if (memcmp(buf, "\0asm", 4) != 0) {
        free(buf); *err_code = "BAD_MAGIC"; return 1;
    }
    if (rd_le32(buf + 4) != 1U) {
        free(buf); *err_code = "BAD_VERSION"; return 1;
    }

    Mod m;
    memset(&m, 0, sizeof(m));
    names_init(&m.names);
    m.digest = fnv1a_update(FNV_OFFSET_BASIS, buf, 8);

    const char *err = NULL;
    size_t pos = 8;

    while (pos < sz) {
        uint8_t sid = buf[pos++];

        Rd top = { buf, sz, pos };
        uint32_t slen;
        err = leb_u32(&top, &slen);
        if (err != NULL) goto done;
        pos = top.pos;

        if ((uint64_t)pos + (uint64_t)slen > (uint64_t)sz) {
            err = "TRUNCATED";
            goto done;
        }
        const uint8_t *sec = buf + pos;
        Rd sr = { sec, (size_t)slen, 0 };

        if (sid == 0x00U) {
            err = parse_custom(&sr, &m);
            if (err != NULL) goto done;
            if (m.zraw != NULL) {
                m.digest = fnv1a_update(m.digest, &sid, 1);
                uint32_t crc_run = 0xFFFFFFFFU;
                uint64_t h = m.digest;
                crc32_fnv_update(m.zraw, m.zraw_len, &crc_run, &h);
                if ((crc_run ^ 0xFFFFFFFFU) != m.z_crc) {
                    err = "BAD_CRC";
                    goto done;
                }
                m.digest = h;
                m.zbytes += (uint64_t)m.zraw_len;
                free(m.zraw);
                m.zraw = NULL;
                m.zraw_len = 0;
            } else {
                m.digest = fnv1a_update(m.digest, &sid, 1);
                m.digest = fnv1a_update(m.digest, sec, (size_t)slen);
            }
        } else if (sid == 0x01U || sid == 0x03U || sid == 0x05U ||
                   sid == 0x07U || sid == 0x0AU) {
            /* Standard section ids must be strictly increasing module-wide. */
            if ((int)sid <= m.std_last) {
                err = "BAD_SECTION_ORDER";
                goto done;
            }
            if (sid == 0x01U)      err = parse_type(&sr, &m);
            else if (sid == 0x03U) err = parse_function(&sr, &m);
            else if (sid == 0x05U) err = parse_memory(&sr, &m);
            else if (sid == 0x07U) err = parse_export(&sr, &m);
            else                   err = parse_code(&sr, &m);
            if (err != NULL) goto done;
            if (sr.pos != (size_t)slen) { err = "BAD_SECTION"; goto done; }

            m.digest = fnv1a_update(m.digest, &sid, 1);
            m.digest = fnv1a_update(m.digest, sec, (size_t)slen);
            m.std_last = (int)sid;
        } else {
            err = "BAD_SECTION";
            goto done;
        }

        pos += (size_t)slen;
    }

    if (m.n_funcs > 0U && !m.code_seen) {
        err = "FUNC_BODY_MISMATCH";
        goto done;
    }

    out->types = m.n_types;
    out->funcs = m.n_funcs;
    out->exports = m.n_exports;
    out->zdata_bytes = m.zbytes;
    out->digest = m.digest;
    err = NULL;

done:
    free(m.zraw);
    names_free(&m.names);
    free(buf);
    if (err != NULL) {
        *err_code = err;
        return 1;
    }
    return 0;
}

static void write_uleb(FILE *f, uint32_t v) {
    do {
        uint8_t b = (uint8_t)(v & 0x7FU);
        v >>= 7;
        if (v) b |= 0x80U;
        fputc(b, f);
    } while (v);
}

static void print_verify_ok(const VerifyResult *r) {
    printf("{\"ok\":true,\"types\":%u,\"funcs\":%u,\"exports\":%u,"
           "\"zdata_bytes\":%llu,\"digest\":\"%016llx\"}\n",
           r->types, r->funcs, r->exports,
           (unsigned long long)r->zdata_bytes,
           (unsigned long long)r->digest);
}

static void print_error(const char *code) {
    printf("{\"ok\":false,\"error\":\"%s\"}\n", code != NULL ? code : "IO_ERROR");
}

/*
 * Builds the fixed 32 MiB-decompressed mixed zdata benchmark module and
 * times only the verification pass (file read + all validation + decode).
 * Emits exactly one JSON object on stdout.
 */
static int run_bench(void) {
    const char *tmp = ".bench_tmp.wasm";
    FILE *f = fopen(tmp, "wb");
    if (f == NULL) {
        fprintf(stderr, "bench: cannot create %s\n", tmp);
        return 1;
    }
    if (fwrite("\0asm\x01\x00\x00\x00", 1, 8, f) != 8) { fclose(f); return 1; }

    const uint32_t n_sec = 128;
    const uint32_t chunk = 262144;
    uint8_t *raw = malloc((size_t)chunk);
    uint8_t *comp = malloc((size_t)chunk + 4096U);
    if (raw == NULL || comp == NULL) {
        free(raw); free(comp); fclose(f);
        return 1;
    }

    for (uint32_t i = 0; i < n_sec; i++) {
        uint8_t pat[64];
        for (int k = 0; k < 64; k++) pat[k] = (uint8_t)((i * 11 + k * 5) & 0xFF);
        for (uint32_t j = 0; j < chunk; j++) raw[j] = pat[j & 63U];

        uint32_t clen = 0;
        comp[clen++] = 63;                       /* literal run of 64 bytes */
        memcpy(comp + clen, pat, 64);
        clen += 64;

        uint32_t rem = chunk - 64U;
        while (rem > 0U) {
            uint32_t ml = rem > 130U ? 130U : rem;
            if (ml < 3U) {
                comp[clen++] = (uint8_t)(ml - 1U);
                memcpy(comp + clen, raw + (chunk - rem), ml);
                clen += ml;
            } else {
                comp[clen++] = (uint8_t)(0x80U | (ml - 3U));
                comp[clen++] = 0;                /* big-endian distance 64 */
                comp[clen++] = 64;
            }
            rem -= ml;
        }

        uint32_t crc = crc32_buf(raw, (size_t)chunk);
        fputc(0, f);                             /* custom section id */
        write_uleb(f, 1U + 5U + 12U + clen);    /* name uleb + "zdata" + hdr + stream */
        fputc(5, f);
        if (fwrite("zdata", 1, 5, f) != 5) { free(raw); free(comp); fclose(f); return 1; }
        uint8_t hdr[12];
        wr_le32(hdr, chunk);
        wr_le32(hdr + 4, clen);
        wr_le32(hdr + 8, crc);
        if (fwrite(hdr, 1, 12, f) != 12 || fwrite(comp, 1, clen, f) != clen) {
            free(raw); free(comp); fclose(f);
            return 1;
        }
    }
    if (fclose(f) != 0) { free(raw); free(comp); return 1; }
    free(raw);
    free(comp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    VerifyResult vr;
    const char *err = NULL;
    int rc = verify_path(tmp, &vr, &err);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);

    if (rc != 0) {
        print_error(err);
        return 1;
    }

    double sec = (double)(t1.tv_sec - t0.tv_sec) +
                 (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = ((double)n_sec * (double)chunk) / (1024.0 * 1024.0);
    double rate = mib / (sec > 1e-9 ? sec : 1e-9);
    printf("{\"ok\":true,\"types\":%u,\"funcs\":%u,\"exports\":%u,"
           "\"zdata_bytes\":%llu,\"digest\":\"%016llx\","
           "\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           vr.types, vr.funcs, vr.exports,
           (unsigned long long)vr.zdata_bytes,
           (unsigned long long)vr.digest,
           sec, rate);
    return 0;
}

int main(int argc, char **argv) {
    crc32_init();
    if (argc == 3 && strcmp(argv[1], "verify") == 0) {
        VerifyResult vr;
        const char *err = NULL;
        int rc = verify_path(argv[2], &vr, &err);
        if (rc == 0) {
            print_verify_ok(&vr);
            return 0;
        }
        print_error(err);
        return 1;
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0)
        return run_bench();
    fprintf(stderr, "usage: wasmchk <verify file | bench>\n");
    return 2;
}
