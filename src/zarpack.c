/*
 * zarpack (ZAR5) - safe multi-type archive decoder / escape auditor.
 *
 * Streaming, bounds-checked implementation of the ZAR5 container spec in
 * README.md.  Every malformed input is rejected with the spec error code and
 * the process exits with status 1; valid archives produce the canonical JSON
 * summary (including the FNV-1a digest over the canonical record stream).
 *
 * Design goals:
 *   - never load the whole archive into memory; bounded 64 KiB read window
 *   - per-member scratch buffers (max 1 MiB uncompressed) reused across members
 *   - table-driven IEEE CRC32 and incremental FNV-1a
 *   - strict header / entry / path / link / bitstream validation
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ------------------------------------------------------------------ */
/* Constants (see README.md format specification)                      */
/* ------------------------------------------------------------------ */

#define ZAR_MAGIC "ZAR5"
#define ZENT_MAGIC "ZENT"
#define HDR_SIZE 32u
#define EH_SIZE 32u

#define MIN_ENTRIES 1u
#define MAX_ENTRIES 4096u
#define MIN_TOTAL_UNCOMP 1u
#define MAX_TOTAL_UNCOMP 67108864u   /* 64 MiB */
#define MIN_LINK_DEPTH 1u
#define MAX_LINK_DEPTH 16u
#define MAX_PATH_LEN 256u
#define MAX_TARGET_LEN 256u
#define MAX_MEMBER_LEN 1048576u      /* 1 MiB per member */
#define MAX_MTIME_SEC 4102444800ULL  /* 2100-01-01T00:00:00Z */

#define READ_BUF_SIZE 65536u
#define NORM_CAP 1024u

#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

/* entry categories */
#define KIND_FILE 1
#define KIND_DIR 2
#define KIND_SYMLINK 3
#define KIND_HARDLINK 4

/* ------------------------------------------------------------------ */
/* Little-endian readers / writers (byte-wise: no unaligned access)    */
/* ------------------------------------------------------------------ */

static uint16_t rd16(const uint8_t *p) {
    return (uint16_t)((unsigned)p[0] | ((unsigned)p[1] << 8));
}

static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t rd64(const uint8_t *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; i++) v |= (uint64_t)p[i] << (i * 8);
    return v;
}

static void wr16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static void wr64(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (i * 8));
}

/* ------------------------------------------------------------------ */
/* IEEE CRC32 (same polynomial / init / xorout as zlib.crc32)          */
/* ------------------------------------------------------------------ */

static uint32_t crc_table[256];

static void crc_init(void) {
    for (uint32_t i = 0; i < 256u; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++) {
            c = (c & 1u) ? (c >> 1) ^ 0xEDB88320u : (c >> 1);
        }
        crc_table[i] = c;
    }
}

static uint32_t crc32_begin(void) { return 0xFFFFFFFFu; }

static uint32_t crc32_feed(uint32_t crc, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) {
        crc = crc_table[(crc ^ d[i]) & 0xFFu] ^ (crc >> 8);
    }
    return crc;
}

static uint32_t crc32_end(uint32_t crc) { return crc ^ 0xFFFFFFFFu; }

/* ------------------------------------------------------------------ */
/* FNV-1a 64-bit digest (canonical record stream, see README/output)  */
/* ------------------------------------------------------------------ */

static uint64_t fnv_upd(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)d[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* ------------------------------------------------------------------ */
/* Strict UTF-8 validation (also rejects embedded NUL)                */
/* ------------------------------------------------------------------ */

static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c == 0x00) return 0;
        if (c < 0x80u) {
            i += 1;
            continue;
        }
        int extra;
        uint32_t cp;
        if ((c & 0xE0u) == 0xC0u) {
            if (c < 0xC2u) return 0;          /* C0/C1 overlong */
            extra = 1;
            cp = (uint32_t)(c & 0x1Fu);
        } else if ((c & 0xF0u) == 0xE0u) {
            extra = 2;
            cp = (uint32_t)(c & 0x0Fu);
        } else if ((c & 0xF8u) == 0xF0u) {
            if (c > 0xF4u) return 0;          /* above U+10FFFF */
            extra = 3;
            cp = (uint32_t)(c & 0x07u);
        } else {
            return 0;                          /* stray continuation / 0xF8+ */
        }
        if (i + (size_t)extra >= n) return 0;  /* truncated sequence */
        for (int j = 1; j <= extra; j++) {
            uint8_t e = s[i + (size_t)j];
            if ((e & 0xC0u) != 0x80u) return 0;
            cp = (cp << 6) | (uint32_t)(e & 0x3Fu);
        }
        if (extra == 2 && cp < 0x800u) return 0;       /* overlong */
        if (extra == 3 && cp < 0x10000u) return 0;    /* overlong */
        if (cp >= 0xD800u && cp <= 0xDFFFu) return 0;  /* surrogate */
        if (cp > 0x10FFFFu) return 0;
        i += (size_t)(extra + 1);
    }
    return 1;
}

/* ------------------------------------------------------------------ */
/* Path shape validation for `path` and hardlink targets.              */
/* Rules: no leading '/', no backslash, no drive prefix "X:", no       */
/* empty segments (//), no trailing '/', no '.' or '..' segments.      */
/* ------------------------------------------------------------------ */

static int ascii_alpha(uint8_t c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

static int path_shape_ok(const uint8_t *p, size_t n) {
    if (n == 0 || n > MAX_PATH_LEN) return 0;
    if (p[0] == '/') return 0;
    for (size_t i = 0; i < n; i++) {
        if (p[i] == '\\') return 0;
    }
    if (p[n - 1] == '/') return 0;
    if (n >= 2 && ascii_alpha(p[0]) && p[1] == ':') return 0; /* C: prefix */

    size_t seg_start = 0;
    for (size_t i = 0; i <= n; i++) {
        if (i == n || p[i] == '/') {
            size_t slen = i - seg_start;
            if (slen == 0) return 0;                    /* empty segment */
            if (slen == 1 && p[seg_start] == '.') return 0;
            if (slen == 2 && p[seg_start] == '.' && p[seg_start + 1] == '.') {
                return 0;
            }
            seg_start = i + 1;
        }
    }
    return 1;
}

/* Lighter lexical rule for symlink targets: absolute / backslash / drive
 * are forbidden, but '.' and '..' segments are allowed and simulated. */
static int symlink_target_shape_ok(const uint8_t *t, size_t n) {
    if (n == 0 || n > MAX_TARGET_LEN) return 0;
    if (t[0] == '/') return 0;
    for (size_t i = 0; i < n; i++) {
        if (t[i] == '\\') return 0;
    }
    if (n >= 2 && ascii_alpha(t[0]) && t[1] == ':') return 0;
    return 1;
}

/* ------------------------------------------------------------------ */
/* Normalize a symlink target against the parent directory of the     */
/* symlink itself.  '.' segments are ignored; '..' pops one segment.  */
/* Returns 0 on success, -1 if normalization escapes the archive root, */
/* -2 if the output buffer is too small.  On success `out` holds the   */
/* NUL-terminated root-relative normalized path (may be empty).        */
/* ------------------------------------------------------------------ */

static int normalize_link(const uint8_t *linkpath, size_t lplen,
                          const uint8_t *target, size_t tlen,
                          char *out, size_t outcap) {
    char work[1024];
    char *segs[256];
    size_t slen[256];
    int nseg = 0;
    int stack[256];
    int sp = 0;

    size_t last_slash = 0;
    for (size_t i = 0; i < lplen; i++) {
        if (linkpath[i] == '/') last_slash = i;
    }
    size_t parent_len = (last_slash > 0) ? last_slash : 0;

    size_t need = parent_len + (tlen != 0 ? 1u : 0u) + tlen + 1u;
    if (need > sizeof(work)) return -2;

    size_t wn = 0;
    if (parent_len != 0) {
        memcpy(work, linkpath, parent_len);
        wn += parent_len;
    }
    if (tlen != 0) {
        work[wn++] = '/';
        memcpy(work + wn, target, tlen);
        wn += tlen;
    }
    work[wn] = '\0';

    /* Split into segments (empty segments are ignored). */
    char *p = work;
    while (*p != '\0') {
        char *start = p;
        while (*p != '\0' && *p != '/') p++;
        size_t L = (size_t)(p - start);
        if (L != 0) {
            if (nseg >= 256) return -2;
            segs[nseg] = start;
            slen[nseg] = L;
            nseg++;
        }
        if (*p == '/') p++;
    }

    for (int i = 0; i < nseg; i++) {
        if (slen[i] == 1 && segs[i][0] == '.') {
            continue;
        }
        if (slen[i] == 2 && segs[i][0] == '.' && segs[i][1] == '.') {
            if (sp == 0) return -1;                 /* pop above root */
            sp--;
            continue;
        }
        if (sp >= 256) return -2;
        stack[sp++] = i;
    }

    size_t outn = 0;
    for (int i = 0; i < sp; i++) {
        size_t L = slen[stack[i]];
        if (outn + (i != 0 ? 1u : 0u) + L + 1u > outcap) return -2;
        if (i != 0) out[outn++] = '/';
        memcpy(out + outn, segs[stack[i]], L);
        outn += L;
    }
    out[outn] = '\0';
    return 0;
}

/* ------------------------------------------------------------------ */
/* Streaming buffered reader (fixed 64 KiB window, no whole-file load)  */
/* ------------------------------------------------------------------ */

typedef struct {
    FILE *fp;
    uint8_t buf[READ_BUF_SIZE];
    size_t pos;   /* consumed offset inside buf */
    size_t len;   /* valid bytes in buf */
} Reader;

/* Returns 0 with data available, 1 at EOF, -1 on I/O error. */
static int br_fill(Reader *r) {
    if (r->pos < r->len) return 0;
    size_t n = fread(r->buf, 1, sizeof(r->buf), r->fp);
    r->pos = 0;
    r->len = n;
    if (n == 0) return ferror(r->fp) ? -1 : 1;
    return 0;
}

/* Read exactly n bytes.  Returns 0 ok, 1 unexpected EOF, -1 I/O error. */
static int br_read(Reader *r, void *dst, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    size_t got = 0;
    while (got < n) {
        if (r->pos >= r->len) {
            int rc = br_fill(r);
            if (rc != 0) return rc;
        }
        size_t avail = r->len - r->pos;
        size_t take = n - got;
        if (take > avail) take = avail;
        memcpy(d + got, r->buf + r->pos, take);
        r->pos += take;
        got += take;
    }
    return 0;
}

/* Zero-copy chunk: point at up to max_want bytes already in the window. */
static int br_chunk(Reader *r, size_t max_want, const uint8_t **ptr, size_t *n) {
    if (r->pos >= r->len) {
        int rc = br_fill(r);
        if (rc != 0) return rc;
    }
    size_t avail = r->len - r->pos;
    *n = avail < max_want ? avail : max_want;
    *ptr = r->buf + r->pos;
    r->pos += *n;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Path registry: open-addressing hash table over path strings.        */
/* Each key is either a registered entry path (term = its kind) or a  */
/* pure ancestor prefix (term == 0).  has_desc marks prefixes that    */
/* already have a registered descendant.                               */
/* ------------------------------------------------------------------ */

typedef struct {
    char *key;        /* owned copy */
    uint32_t klen;
    uint8_t used;
    uint8_t term;     /* 0 = prefix only; otherwise KIND_* of entry */
    uint8_t has_desc;
    int eidx;         /* entry array index when term != 0 */
} HSlot;

typedef struct {
    HSlot *s;
    size_t cap;
    size_t n;
} HTable;

static void ht_init(HTable *h) {
    h->cap = 16;
    h->n = 0;
    h->s = (HSlot *)calloc(h->cap, sizeof(HSlot));
}

static void ht_free(HTable *h) {
    if (h->s != NULL) {
        for (size_t i = 0; i < h->cap; i++) free(h->s[i].key);
        free(h->s);
        h->s = NULL;
    }
    h->cap = h->n = 0;
}

static uint64_t ht_hash(const uint8_t *key, uint32_t klen) {
    return fnv_upd(FNV_OFFSET, key, klen);
}

static HSlot *ht_find(HTable *h, const uint8_t *key, uint32_t klen) {
    if (h->s == NULL) return NULL;
    size_t mask = h->cap - 1u;
    size_t i = (size_t)(ht_hash(key, klen) & (uint64_t)mask);
    while (h->s[i].used) {
        if (h->s[i].klen == klen && memcmp(h->s[i].key, key, klen) == 0) {
            return &h->s[i];
        }
        i = (i + 1u) & mask;
    }
    return NULL;
}

static int ht_grow(HTable *h, size_t newcap) {
    HSlot *ns = (HSlot *)calloc(newcap, sizeof(HSlot));
    if (ns == NULL) return -1;
    HSlot *old = h->s;
    size_t oldcap = h->cap;
    h->s = ns;
    h->cap = newcap;
    for (size_t i = 0; i < oldcap; i++) {
        if (!old[i].used) continue;
        size_t mask = newcap - 1u;
        size_t j = (size_t)(ht_hash((const uint8_t *)old[i].key, old[i].klen) &
                            (uint64_t)mask);
        while (ns[j].used) j = (j + 1u) & mask;
        ns[j] = old[i]; /* transfers ownership of key */
    }
    free(old);
    return 0;
}

/* Find or create a slot for key.  Returns NULL on allocation failure. */
static HSlot *ht_put(HTable *h, const uint8_t *key, uint32_t klen) {
    HSlot *ex = ht_find(h, key, klen);
    if (ex != NULL) return ex;
    if ((h->n + 1u) * 10u > h->cap * 7u) {
        if (ht_grow(h, h->cap * 2u) != 0) return NULL;
    }
    size_t mask = h->cap - 1u;
    size_t i = (size_t)(ht_hash(key, klen) & (uint64_t)mask);
    while (h->s[i].used) i = (i + 1u) & mask;
    HSlot *s = &h->s[i];
    s->used = 1;
    s->klen = klen;
    s->key = (char *)malloc((size_t)klen + 1u);
    if (s->key == NULL) {
        s->used = 0;
        return NULL;
    }
    memcpy(s->key, key, klen);
    s->key[klen] = '\0';
    s->term = 0;
    s->has_desc = 0;
    s->eidx = -1;
    h->n++;
    return s;
}

/* ------------------------------------------------------------------ */
/* Parsed entry records (needed for post-read symlink chain resolution)*/
/* ------------------------------------------------------------------ */

typedef struct {
    uint8_t kind;
    uint16_t mode;
    uint32_t plen;
    uint32_t tlen;
    uint32_t clen;
    uint32_t ulen;
    uint32_t pcrc;
    uint64_t mtime;
    char *path;   /* owned, NUL-terminated, plen bytes */
    char *target;  /* owned or NULL, tlen bytes */
} Entry;

typedef struct {
    Entry *e;
    size_t n;
    size_t cap;
} EntryArr;

static Entry *earr_push(EntryArr *a) {
    if (a->n == a->cap) {
        size_t nc = a->cap ? a->cap * 2u : 16u;
        Entry *ne = (Entry *)realloc(a->e, nc * sizeof(Entry));
        if (ne == NULL) return NULL;
        a->e = ne;
        a->cap = nc;
    }
    Entry *e = &a->e[a->n];
    memset(e, 0, sizeof(*e));
    a->n++;
    return e;
}

static void earr_free(EntryArr *a) {
    for (size_t i = 0; i < a->n; i++) {
        free(a->e[i].path);
        free(a->e[i].target);
    }
    free(a->e);
    a->e = NULL;
    a->n = a->cap = 0;
}

/* ------------------------------------------------------------------ */
/* ZAR5 decoding                                                       */
/* ------------------------------------------------------------------ */

static int decode_path(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) {
        if (!silent) printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }

    Reader rd;
    rd.fp = fp;
    rd.pos = 0;
    rd.len = 0;

    HTable ht;
    ht_init(&ht);

    EntryArr entries;
    entries.e = NULL;
    entries.n = 0;
    entries.cap = 0;

    uint8_t *comp_buf = NULL;
    size_t comp_cap = 0;
    uint8_t *out_buf = NULL;
    size_t out_cap = 0;

    uint64_t digest = FNV_OFFSET;
    uint64_t total_uncomp = 0;
    uint64_t nfiles = 0;
    uint64_t nlinks = 0;
    uint32_t entry_count = 0;
    uint32_t max_total = 0;
    uint32_t max_depth = 0;
    uint16_t flags = 0;

    int rc = 1;
    const char *err = NULL;

    /* ---- File header (32 bytes) ---- */
    uint8_t hdr[HDR_SIZE];
    if (br_read(&rd, hdr, HDR_SIZE) != 0) {
        err = "TRUNCATED";
        goto cleanup;
    }
    if (memcmp(hdr, ZAR_MAGIC, 4) != 0) {
        err = "BAD_MAGIC";
        goto cleanup;
    }
    uint16_t version = rd16(hdr + 4);
    if (version != 5) {
        err = "BAD_VERSION";
        goto cleanup;
    }
    flags = rd16(hdr + 6);
    if ((flags & (uint16_t)~1u) != 0) {
        err = "BAD_FLAGS";
        goto cleanup;
    }
    entry_count = rd32(hdr + 8);
    max_total = rd32(hdr + 12);
    max_depth = rd32(hdr + 16);
    uint64_t reserved = rd64(hdr + 20);
    uint32_t hdr_crc = rd32(hdr + 28);

    if (entry_count < MIN_ENTRIES || entry_count > MAX_ENTRIES ||
        max_total < MIN_TOTAL_UNCOMP || max_total > MAX_TOTAL_UNCOMP ||
        max_depth < MIN_LINK_DEPTH || max_depth > MAX_LINK_DEPTH ||
        reserved != 0) {
        err = "BAD_HEADER";
        goto cleanup;
    }
    if (crc32_end(crc32_feed(crc32_begin(), hdr, 28)) != hdr_crc) {
        err = "BAD_CRC";
        goto cleanup;
    }

    /* ---- Member entries ---- */
    for (uint32_t ei = 0; ei < entry_count; ei++) {
        uint8_t eh[EH_SIZE];
        if (br_read(&rd, eh, EH_SIZE) != 0) {
            err = "TRUNCATED";
            goto cleanup;
        }
        if (memcmp(eh, ZENT_MAGIC, 4) != 0) {
            err = "BAD_ENTRY_MAGIC";
            goto cleanup;
        }

        uint8_t kind = eh[4];
        uint8_t codec = eh[5];
        uint16_t mode = rd16(eh + 6);
        uint16_t plen = rd16(eh + 8);
        uint16_t tlen = rd16(eh + 10);
        uint32_t clen = rd32(eh + 12);
        uint32_t ulen = rd32(eh + 16);
        uint64_t mtime = rd64(eh + 20);
        uint32_t pcrc = rd32(eh + 28);

        if (kind < KIND_FILE || kind > KIND_HARDLINK) {
            err = "BAD_KIND";
            goto cleanup;
        }
        if (codec > 1u || (codec == 1u && (kind != KIND_FILE || (flags & 1u) == 0))) {
            err = "BAD_CODEC";
            goto cleanup;
        }
        if ((mode & (uint16_t)~0x1FFu) != 0) {   /* only 0..0777 */
            err = "BAD_MODE";
            goto cleanup;
        }
        if (plen < 1u || plen > MAX_PATH_LEN) {
            err = "BAD_PATH";
            goto cleanup;
        }
        if (kind == KIND_SYMLINK || kind == KIND_HARDLINK) {
            if (tlen < 1u || tlen > MAX_TARGET_LEN) {
                err = "BAD_LINK";
                goto cleanup;
            }
        } else {
            if (tlen != 0u) {
                err = "BAD_LINK";
                goto cleanup;
            }
        }

        /* Length / bomb rules. */
        if (kind != KIND_FILE) {
            if (clen != 0u || ulen != 0u) {
                err = "BAD_LENGTH";
                goto cleanup;
            }
            if (pcrc != 0u) {
                err = "BAD_CRC";
                goto cleanup;
            }
        } else {
            if (clen > MAX_MEMBER_LEN || ulen > MAX_MEMBER_LEN) {
                err = "BAD_LENGTH";
                goto cleanup;
            }
            if (codec == 0u) {
                if (clen != ulen) {
                    err = "BAD_LENGTH";
                    goto cleanup;
                }
            } else {
                if (clen == 0u || ulen == 0u) {
                    err = "BAD_LENGTH";
                    goto cleanup;
                }
                if ((uint64_t)ulen > (uint64_t)clen * 32u) {
                    err = "BOMB_LIMIT";
                    goto cleanup;
                }
            }
            if (total_uncomp + (uint64_t)ulen > (uint64_t)max_total) {
                err = "BOMB_LIMIT";
                goto cleanup;
            }
            total_uncomp += (uint64_t)ulen;
        }

        if (mtime > MAX_MTIME_SEC) {
            err = "BAD_MTIME";
            goto cleanup;
        }

        /* ---- path bytes ---- */
        uint8_t pathbuf[MAX_PATH_LEN + 1u];
        if (br_read(&rd, pathbuf, plen) != 0) {
            err = "TRUNCATED";
            goto cleanup;
        }
        pathbuf[plen] = '\0';
        if (!utf8_valid(pathbuf, plen)) {
            err = "BAD_UTF8";
            goto cleanup;
        }
        if (!path_shape_ok(pathbuf, plen)) {
            err = "PATH_TRAVERSAL";
            goto cleanup;
        }

        /* ---- target bytes (links only) ---- */
        uint8_t tgtbuf[MAX_TARGET_LEN + 1u];
        if (tlen != 0u) {
            if (br_read(&rd, tgtbuf, tlen) != 0) {
                err = "TRUNCATED";
                goto cleanup;
            }
            tgtbuf[tlen] = '\0';
            if (!utf8_valid(tgtbuf, tlen)) {
                err = "BAD_UTF8";
                goto cleanup;
            }
        }

        if (kind == KIND_SYMLINK) {
            if (!symlink_target_shape_ok(tgtbuf, tlen)) {
                err = "PATH_TRAVERSAL";
                goto cleanup;
            }
            char norm[NORM_CAP];
            int nr = normalize_link(pathbuf, plen, tgtbuf, tlen, norm, sizeof(norm));
            if (nr == -1) {
                err = "SYMLINK_ESCAPE";
                goto cleanup;
            }
            if (nr != 0) {
                err = "BAD_PATH";
                goto cleanup;
            }
        } else if (kind == KIND_HARDLINK) {
            if (!path_shape_ok(tgtbuf, tlen)) {
                err = "PATH_TRAVERSAL";
                goto cleanup;
            }
            HSlot *t = ht_find(&ht, tgtbuf, tlen);
            if (t == NULL || t->term != KIND_FILE) {
                /* missing, directory, symlink, hardlink or self */
                err = "BAD_LINK";
                goto cleanup;
            }
        }

        /* ---- tree / conflict checks against already registered entries ---- */
        HSlot *self = ht_find(&ht, pathbuf, plen);
        if (self != NULL && self->term != 0) {
            err = "PATH_CONFLICT"; /* duplicate same-name path */
            goto cleanup;
        }
        for (uint32_t i = 0; i < plen; i++) {
            if (pathbuf[i] != '/') continue;
            HSlot *a = ht_find(&ht, pathbuf, i); /* ancestor prefix [0,i) */
            if (a == NULL || a->term == 0) continue;
            if (a->term == KIND_SYMLINK) {
                err = "SYMLINK_ESCAPE"; /* child path through symlink prefix */
                goto cleanup;
            }
            if (a->term == KIND_FILE || a->term == KIND_HARDLINK) {
                err = "PATH_CONFLICT"; /* child under non-directory */
                goto cleanup;
            }
            /* KIND_DIR ancestor is allowed */
        }
        if (self != NULL && self->has_desc && kind != KIND_DIR) {
            err = "PATH_CONFLICT"; /* current non-dir is ancestor of existing */
            goto cleanup;
        }

        /* ---- canonical digest record: header fields + path + target ---- */
        uint8_t rec[11];
        rec[0] = kind;
        wr16(rec + 1, mode);
        wr16(rec + 3, plen);
        wr16(rec + 5, tlen);
        wr32(rec + 7, ulen);
        digest = fnv_upd(digest, rec, sizeof(rec));
        digest = fnv_upd(digest, pathbuf, plen);
        digest = fnv_upd(digest, tgtbuf, tlen);

        /* ---- payload ---- */
        if (kind == KIND_FILE) {
            uint32_t crc = crc32_begin();
            if (codec == 0u) {
                /* Raw: stream straight from the reader window, zero copy. */
                uint32_t remaining = clen;
                while (remaining != 0u) {
                    const uint8_t *chunk;
                    size_t cn;
                    int chrrc = br_chunk(&rd, (size_t)remaining, &chunk, &cn);
                    if (chrrc != 0) {
                        err = "TRUNCATED";
                        goto cleanup;
                    }
                    crc = crc32_feed(crc, chunk, cn);
                    digest = fnv_upd(digest, chunk, cn);
                    remaining -= (uint32_t)cn;
                }
            } else {
                /* LZ77 flag-group bitstream: read comp block, decompress
                 * into the reused bounded output buffer. */
                if (comp_cap < (size_t)clen) {
                    uint8_t *np = (uint8_t *)realloc(comp_buf, (size_t)clen ? (size_t)clen : 1u);
                    if (np == NULL) {
                        err = "IO_ERROR";
                        goto cleanup;
                    }
                    comp_buf = np;
                    comp_cap = (size_t)clen;
                }
                if (br_read(&rd, comp_buf, clen) != 0) {
                    err = "TRUNCATED";
                    goto cleanup;
                }
                if (out_cap < (size_t)ulen) {
                    uint8_t *no = (uint8_t *)realloc(out_buf, (size_t)ulen ? (size_t)ulen : 1u);
                    if (no == NULL) {
                        err = "IO_ERROR";
                        goto cleanup;
                    }
                    out_buf = no;
                    out_cap = (size_t)ulen;
                }

                size_t ip = 0; /* consumed comp bytes */
                size_t op = 0; /* produced output bytes */
                int lz_bad = 0;

                while (op < (size_t)ulen) {
                    if (ip >= (size_t)clen) { lz_bad = 1; break; }
                    uint8_t ctrl = comp_buf[ip++];
                    for (int b = 0; b < 8; b++) {
                        if (op >= (size_t)ulen) break; /* stop as soon as full */
                        if ((ctrl & (1u << b)) == 0u) {
                            /* literal byte */
                            if (ip >= (size_t)clen) { lz_bad = 1; break; }
                            out_buf[op++] = comp_buf[ip++];
                        } else {
                            /* match token: dist = (tok>>4)+1, len = (tok&0xF)+3 */
                            if (ip + 2u > (size_t)clen) { lz_bad = 1; break; }
                            uint16_t tok = rd16(comp_buf + ip);
                            ip += 2;
                            uint32_t dist = (uint32_t)(tok >> 4) + 1u;
                            uint32_t mlen = (uint32_t)(tok & 0x0Fu) + 3u;
                            if ((size_t)dist > op) { lz_bad = 1; break; } /* backtrack OOB */
                            if ((uint64_t)op + (uint64_t)mlen > (uint64_t)ulen) {
                                lz_bad = 1; break;                          /* output overflow */
                            }
                            /* byte-wise copy also handles overlapping RLE */
                            for (uint32_t k = 0; k < mlen; k++) {
                                out_buf[op] = out_buf[op - (size_t)dist];
                                op++;
                            }
                        }
                    }
                    if (lz_bad) break;
                }

                if (lz_bad || op != (size_t)ulen || ip != (size_t)clen) {
                    err = "BAD_LZ"; /* OOB / truncation / leftover input */
                    goto cleanup;
                }
                crc = crc32_feed(crc, out_buf, (size_t)ulen);
                digest = fnv_upd(digest, out_buf, (size_t)ulen);
            }

            if (crc32_end(crc) != pcrc) {
                err = "BAD_CRC";
                goto cleanup;
            }
            nfiles++;
        } else if (kind == KIND_SYMLINK || kind == KIND_HARDLINK) {
            nlinks++;
        }

        /* ---- register path tree node + ancestor prefixes ---- */
        Entry *e = earr_push(&entries);
        if (e == NULL) {
            err = "IO_ERROR";
            goto cleanup;
        }
        e->kind = kind;
        e->mode = mode;
        e->plen = plen;
        e->tlen = tlen;
        e->clen = clen;
        e->ulen = ulen;
        e->pcrc = pcrc;
        e->mtime = mtime;
        e->path = (char *)malloc((size_t)plen + 1u);
        if (e->path == NULL) {
            err = "IO_ERROR";
            goto cleanup;
        }
        memcpy(e->path, pathbuf, plen);
        e->path[plen] = '\0';
        if (tlen != 0u) {
            e->target = (char *)malloc((size_t)tlen + 1u);
            if (e->target == NULL) {
                err = "IO_ERROR";
                goto cleanup;
            }
            memcpy(e->target, tgtbuf, tlen);
            e->target[tlen] = '\0';
        }

        HSlot *ps = ht_put(&ht, pathbuf, plen);
        if (ps == NULL) {
            err = "IO_ERROR";
            goto cleanup;
        }
        ps->term = kind;
        ps->eidx = (int)(entries.n - 1u);

        for (uint32_t i = 0; i < plen; i++) {
            if (pathbuf[i] != '/') continue;
            HSlot *a = ht_put(&ht, pathbuf, i);
            if (a == NULL) {
                err = "IO_ERROR";
                goto cleanup;
            }
            a->has_desc = 1;
        }
    }

    /* ---- no trailing bytes allowed after entry_count members ---- */
    uint8_t tail;
    int trc = br_read(&rd, &tail, 1);
    if (trc == 0) {
        err = "TRAILING_DATA";
        goto cleanup;
    }
    if (trc < 0) {
        err = "IO_ERROR";
        goto cleanup;
    }

    /* ---- post-read symlink chain / loop / depth resolution ---- */
    for (size_t si = 0; si < entries.n; si++) {
        if (entries.e[si].kind != KIND_SYMLINK) continue;

        int seen[64];
        int nseen = 0;
        uint32_t hops = 0;
        int cur = (int)si;

        for (;;) {
            for (int v = 0; v < nseen; v++) {
                if (seen[v] == cur) {
                    err = "SYMLINK_LOOP";
                    goto cleanup;
                }
            }
            if (nseen >= 64) {
                err = "SYMLINK_LOOP";
                goto cleanup;
            }
            seen[nseen++] = cur;
            hops++;
            if (hops > max_depth) {
                err = "SYMLINK_LOOP";
                goto cleanup;
            }

            Entry *ce = &entries.e[cur];
            char norm[NORM_CAP];
            int nr = normalize_link((const uint8_t *)ce->path, ce->plen,
                                    (const uint8_t *)ce->target, ce->tlen,
                                    norm, sizeof(norm));
            if (nr == -1) {
                err = "SYMLINK_ESCAPE";
                goto cleanup;
            }
            if (nr != 0 || norm[0] == '\0') break; /* dangling / root target */

            HSlot *t = ht_find(&ht, (const uint8_t *)norm, (uint32_t)strlen(norm));
            if (t == NULL || t->term != KIND_SYMLINK) break; /* chain ends */
            cur = t->eidx;
        }
    }

    if (out_bytes != NULL) *out_bytes = total_uncomp;
    if (!silent) {
        printf("{\"ok\":true,\"entries\":%u,\"files\":%llu,\"links\":%llu,"
               "\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               entry_count,
               (unsigned long long)nfiles,
               (unsigned long long)nlinks,
               (unsigned long long)total_uncomp,
               (unsigned long long)digest);
    }
    rc = 0;

cleanup:
    if (rc != 0 && err != NULL && !silent) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", err);
    }
    earr_free(&entries);
    ht_free(&ht);
    free(comp_buf);
    free(out_buf);
    if (fp != NULL) fclose(fp);
    return rc;
}

/* ------------------------------------------------------------------ */
/* Built-in 32 MiB multi-member streaming benchmark                    */
/* ------------------------------------------------------------------ */

static int run_bench(void) {
    const char *path = "bench_tmp.zar";
    FILE *fp = fopen(path, "wb");
    if (fp == NULL) return 1;

    const uint32_t count = 64;
    const uint32_t fsz = 524288u; /* 512 KiB per member -> 32 MiB total */

    uint8_t hdr[HDR_SIZE];
    memcpy(hdr, ZAR_MAGIC, 4);
    wr16(hdr + 4, 5);
    wr16(hdr + 6, 0);
    wr32(hdr + 8, count);
    wr32(hdr + 12, MAX_TOTAL_UNCOMP);
    wr32(hdr + 16, 8);
    wr64(hdr + 20, 0);
    wr32(hdr + 28, crc32_end(crc32_feed(crc32_begin(), hdr, 28)));
    fwrite(hdr, 1, HDR_SIZE, fp);

    uint8_t *data = (uint8_t *)malloc((size_t)fsz);
    if (data == NULL) {
        fclose(fp);
        remove(path);
        return 1;
    }
    for (uint32_t i = 0; i < fsz; i++) data[i] = (uint8_t)((i * 31u + 7u) & 0xFFu);
    uint32_t dcrc = crc32_end(crc32_feed(crc32_begin(), data, fsz));

    for (uint32_t i = 0; i < count; i++) {
        char name[32];
        int nlen = snprintf(name, sizeof(name), "pkg/file_%03u.bin", i);
        if (nlen < 0 || (size_t)nlen > sizeof(name)) {
            free(data);
            fclose(fp);
            remove(path);
            return 1;
        }
        uint8_t eh[EH_SIZE];
        memcpy(eh, ZENT_MAGIC, 4);
        eh[4] = KIND_FILE;
        eh[5] = 0; /* raw */
        wr16(eh + 6, 00644);
        wr16(eh + 8, (uint16_t)nlen);
        wr16(eh + 10, 0);
        wr32(eh + 12, fsz);
        wr32(eh + 16, fsz);
        wr64(eh + 20, 1700000000ULL + i);
        wr32(eh + 28, dcrc);
        fwrite(eh, 1, EH_SIZE, fp);
        fwrite(name, 1, (size_t)nlen, fp);
        fwrite(data, 1, fsz, fp);
    }
    free(data);
    if (fclose(fp) != 0) {
        remove(path);
        return 1;
    }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = decode_path(path, 1, &total_bytes);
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

/* ------------------------------------------------------------------ */

int main(int argc, char **argv) {
    crc_init();
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        return decode_path(argv[2], 0, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    fprintf(stderr, "usage: zarpack <decode file|bench>\n");
    return 2;
}
