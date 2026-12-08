#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>

/* ------------------------------------------------------------------ */
/* ARK3 format constants                                               */
/* ------------------------------------------------------------------ */
#define ARK_MAGIC            "ARK3"
#define ARK_VERSION          3u
#define FILE_HDR_SIZE        16u
#define ENTRY_HDR_SIZE       128u
#define NAME_FIELD_SIZE      64u
#define LINK_FIELD_SIZE      32u
#define OCTAL_FIELD_SIZE     12u

#define NAME_OFF             0
#define LINK_OFF             64
#define OCTAL_OFF            96
#define COMP_OFF             108
#define METHOD_OFF           112
#define TYPE_OFF             113
#define PAD_OFF              114
#define DATA_CRC_OFF         116
#define RESV32_OFF           120
#define META_CRC_OFF         124

#define MAX_RAW_ENTRY        (4u * 1024u * 1024u)   /* 4 MiB per entry   */
#define MAX_TOTAL_RAW        (32u * 1024u * 1024u)  /* 32 MiB cumulative */
#define IO_CHUNK_SIZE        (64u * 1024u)

#define TYPE_REG             ((uint8_t)'0')
#define TYPE_SYMLINK         ((uint8_t)'2')
#define TYPE_DIR             ((uint8_t)'5')

#define FNV_OFFSET           0xcbf29ce484222325ULL
#define FNV_PRIME            0x100000001b3ULL

#define CRC_INIT_STATE       0xFFFFFFFFu

/* ------------------------------------------------------------------ */
/* small helpers                                                       */
/* ------------------------------------------------------------------ */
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
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
}
static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static void emit_error(const char *code, size_t offset) {
    printf("{\"ok\":false,\"error\":\"%s\",\"offset\":%zu}\n", code, offset);
}

/* ------------------------------------------------------------------ */
/* IEEE CRC32 (same polynomial/init/xor as zlib), table driven and    */
/* incremental so multi-megabyte streams are handled in one pass.      */
/* ------------------------------------------------------------------ */
static uint32_t crc_table[256];

static void crc32_init_table(void) {
    for (uint32_t i = 0; i < 256u; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc_table[i] = c;
    }
}

static inline uint32_t crc32_update(uint32_t crc, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i)
        crc = crc_table[(crc ^ p[i]) & 0xFFu] ^ (crc >> 8);
    return crc;
}

static inline uint32_t crc32_final(uint32_t crc) { return crc ^ 0xFFFFFFFFu; }

static uint32_t crc32_calc(const uint8_t *data, size_t len) {
    return crc32_final(crc32_update(CRC_INIT_STATE, data, len));
}

/* ------------------------------------------------------------------ */
/* FNV-1a 64-bit digest                                                */
/* ------------------------------------------------------------------ */
static uint64_t fnv_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* ------------------------------------------------------------------ */
/* Compact open-addressed byte-key map (used for path / prefix sets).  */
/* Keys are NUL-terminated copies; slots with key==NULL are empty.     */
/* ------------------------------------------------------------------ */
typedef struct {
    uint8_t *key;
    uint32_t len;
    uint8_t  val;
} MapSlot;

typedef struct {
    MapSlot *slots;
    uint32_t cap;   /* power of two */
    uint32_t count;
} StrMap;

static uint64_t map_hash(const uint8_t *k, uint32_t len) {
    uint64_t h = FNV_OFFSET;
    for (uint32_t i = 0; i < len; ++i) {
        h ^= (uint64_t)k[i];
        h *= FNV_PRIME;
    }
    return h;
}

static int map_init(StrMap *m, uint32_t cap) {
    m->cap = cap ? cap : 16u;
    m->count = 0;
    m->slots = (MapSlot *)calloc(m->cap, sizeof(MapSlot));
    return m->slots != NULL;
}

static void map_free(StrMap *m) {
    if (!m->slots) return;
    for (uint32_t i = 0; i < m->cap; ++i) free(m->slots[i].key);
    free(m->slots);
    m->slots = NULL;
    m->cap = 0;
    m->count = 0;
}

static uint32_t map_find_slot(const StrMap *m, const uint8_t *k, uint32_t len) {
    uint32_t mask = m->cap - 1u;
    uint32_t i = (uint32_t)(map_hash(k, len) & (uint64_t)mask);
    while (m->slots[i].key != NULL) {
        if (m->slots[i].len == len && memcmp(m->slots[i].key, k, len) == 0)
            return i;
        i = (i + 1u) & mask;
    }
    return i;
}

static int map_get(const StrMap *m, const uint8_t *k, uint32_t len, uint8_t *val) {
    uint32_t i = map_find_slot(m, k, len);
    if (m->slots[i].key == NULL) return 0;
    if (val != NULL) *val = m->slots[i].val;
    return 1;
}

static int map_grow(StrMap *m) {
    uint32_t old_cap = m->cap;
    MapSlot *old_slots = m->slots;
    uint32_t new_cap = old_cap * 2u;
    MapSlot *new_slots = (MapSlot *)calloc(new_cap, sizeof(MapSlot));
    if (!new_slots) return -1;
    m->slots = new_slots;
    m->cap = new_cap;
    m->count = 0;
    for (uint32_t i = 0; i < old_cap; ++i) {
        if (old_slots[i].key == NULL) continue;
        uint32_t s = map_find_slot(m, old_slots[i].key, old_slots[i].len);
        m->slots[s].key = old_slots[i].key;
        m->slots[s].len = old_slots[i].len;
        m->slots[s].val = old_slots[i].val;
        m->count++;
    }
    free(old_slots);
    return 0;
}

/* Returns 0 on success, -1 on allocation failure. */
static int map_put(StrMap *m, const uint8_t *k, uint32_t len, uint8_t val) {
    if ((uint64_t)(m->count + 1u) * 10u > (uint64_t)m->cap * 7u) {
        if (map_grow(m) != 0) return -1;
    }
    uint32_t i = map_find_slot(m, k, len);
    if (m->slots[i].key != NULL) {
        m->slots[i].val = val;
        return 0;
    }
    uint8_t *kc = (uint8_t *)malloc((size_t)len + 1u);
    if (!kc) return -1;
    memcpy(kc, k, len);
    kc[len] = 0;
    m->slots[i].key = kc;
    m->slots[i].len = len;
    m->slots[i].val = val;
    m->count++;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Strict UTF-8 validation (RFC 3629)                                 */
/* ------------------------------------------------------------------ */
static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        uint32_t cp;
        size_t need;
        if (c < 0x80u) { i++; continue; }
        if ((c & 0xE0u) == 0xC0u) {
            need = 2; cp = (uint32_t)(c & 0x1Fu);
            if (cp < 2u) return 0; /* overlong */
        } else if ((c & 0xF0u) == 0xE0u) {
            need = 3; cp = (uint32_t)(c & 0x0Fu);
        } else if ((c & 0xF8u) == 0xF0u) {
            need = 4; cp = (uint32_t)(c & 0x07u);
            if (cp > 4u) return 0;
        } else {
            return 0;
        }
        if (i + need > n) return 0;
        for (size_t k = 1; k < need; ++k) {
            uint8_t d = s[i + k];
            if ((d & 0xC0u) != 0x80u) return 0;
            cp = (cp << 6) | (uint32_t)(d & 0x3Fu);
        }
        if (need == 3 && cp < 0x800u) return 0;
        if (need == 4 && (cp < 0x10000u || cp > 0x10FFFFu)) return 0;
        if (cp >= 0xD800u && cp <= 0xDFFFu) return 0; /* surrogates */
        i += need;
    }
    return 1;
}

/* ------------------------------------------------------------------ */
/* Entry name field: bounded NUL scan (a full 64-byte field with no   */
/* NUL is a legal maximum-length name), then canonical path rules.     */
/* ------------------------------------------------------------------ */
static const char *name_field_check(const uint8_t *f, size_t *out_len) {
    size_t n = 0;
    while (n < NAME_FIELD_SIZE && f[n] != 0) n++;
    *out_len = n;

    if (n == 0) return "EMPTY_NAME";
    if (!utf8_valid(f, n)) return "BAD_NAME_UTF8";
    if (f[0] == '/') return "ABSOLUTE_PATH";
    if (f[n - 1] == '/') return "BAD_NAME_SEGMENT"; /* trailing slash */

    size_t i = 0;
    while (i < n) {
        size_t j = i;
        while (j < n && f[j] != '/') j++;
        size_t seg = j - i;
        if (seg == 0) return "BAD_NAME_SEGMENT"; /* leading / or // */
        for (size_t k = i; k < j; ++k) {
            uint8_t c = f[k];
            if (c == '\\') return "BAD_NAME_BACKSLASH";
            if (c < 0x20u || c == 0x7Fu) return "BAD_NAME_CONTROL";
        }
        if (seg == 1 && f[i] == '.') return "BAD_NAME_DOT_SEGMENT";
        if (seg == 2 && f[i] == '.' && f[i + 1] == '.') return "PATH_TRAVERSAL";
        i = j + 1;
    }
    return NULL;
}

static const char *link_field_length(const uint8_t *f, size_t *out_len) {
    size_t n = 0;
    while (n < LINK_FIELD_SIZE && f[n] != 0) n++;
    *out_len = n;
    return NULL;
}

/* Resolve a symlink target against the directory of its entry name
 * using a lexical component depth.  Any ".." that would pop the root
 * means the link escapes the archive root. */
static const char *link_target_check(const uint8_t *name, size_t nlen,
                                     const uint8_t *link, size_t llen) {
    if (llen == 0) return "BAD_LINK_EMPTY";
    for (size_t i = 0; i < llen; ++i) {
        uint8_t c = link[i];
        if (c == '\\' || c < 0x20u || c == 0x7Fu) return "BAD_LINK_CHAR";
    }
    if (link[0] == '/') return "LINK_ESCAPE";

    size_t depth = 0;

    /* Directory components of the (already validated) entry name. */
    size_t last_slash = (size_t)-1;
    for (size_t k = 0; k < nlen; ++k)
        if (name[k] == '/') last_slash = k;
    size_t dir_end = (last_slash == (size_t)-1) ? 0u : last_slash;

    size_t i = 0;
    while (i < dir_end) {
        size_t j = i;
        while (j < dir_end && name[j] != '/') j++;
        depth++; /* every name directory segment is a real component */
        i = j + 1;
    }

    /* Link target components. */
    i = 0;
    while (i < llen) {
        size_t j = i;
        while (j < llen && link[j] != '/') j++;
        size_t seg = j - i;
        if (seg != 0) {
            if (seg == 1 && link[i] == '.') {
                /* "." stays at the current level */
            } else if (seg == 2 && link[i] == '.' && link[i + 1] == '.') {
                if (depth == 0) return "LINK_ESCAPE";
                depth--;
            } else {
                depth++;
            }
        }
        i = j + 1;
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Octal size field: only '0'..'7' digits with optional leading /     */
/* trailing spaces and NUL padding, at least one digit.               */
/* ------------------------------------------------------------------ */
static const char *octal_size_check(const uint8_t f[OCTAL_FIELD_SIZE], uint32_t *out) {
    int first = -1;
    int last = -1;
    for (int i = 0; i < (int)OCTAL_FIELD_SIZE; ++i) {
        uint8_t c = f[i];
        if (c >= '0' && c <= '7') {
            if (first < 0) first = i;
            last = i;
        } else if (c != ' ' && c != 0) {
            return "BAD_OCTAL";
        }
    }
    if (first < 0) return "BAD_OCTAL";

    uint64_t v = 0;
    for (int i = first; i <= last; ++i) {
        uint8_t c = f[i];
        if (c < '0' || c > '7') return "BAD_OCTAL"; /* space/NUL inside run */
        v = v * 8u + (uint64_t)(c - '0');
        if (v > (uint64_t)MAX_RAW_ENTRY) return "SIZE_TOO_LARGE";
    }
    *out = (uint32_t)v;
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Streaming LSB-first bit reader over exactly clen body bytes.       */
/* Every bit access is bounds checked; no out-of-range indexing.      */
/* ------------------------------------------------------------------ */
typedef struct {
    FILE    *fp;
    size_t   bytes_left; /* compressed bytes not yet pulled via fgetc */
    uint64_t acc;        /* accumulated bits, LSB first */
    int      nbits;      /* valid bits currently in acc */
    uint64_t bitpos;     /* bits handed to the decoder */
    int      err;
} BitReader;

static void br_init(BitReader *br, FILE *fp, size_t clen) {
    memset(br, 0, sizeof(*br));
    br->fp = fp;
    br->bytes_left = clen;
}

static uint32_t br_read(BitReader *br, int n) {
    if (br->err) return 0;
    while (br->nbits < n) {
        if (br->bytes_left == 0) { br->err = 1; return 0; }
        int c = fgetc(br->fp);
        if (c == EOF) { br->err = 1; return 0; }
        br->bytes_left -= 1;
        br->acc |= (uint64_t)(uint8_t)c << br->nbits;
        br->nbits += 8;
    }
    uint32_t mask = (uint32_t)((1u << n) - 1u);
    uint32_t v = (uint32_t)(br->acc & (uint64_t)mask);
    br->acc >>= n;
    br->nbits -= n;
    br->bitpos += (uint64_t)n;
    return v;
}

/* Number of stream bits not yet consumed by token reads (includes the
 * zero-padding high bits of the final byte and any whole extra bytes). */
static uint64_t br_remaining_bits(const BitReader *br) {
    return (uint64_t)br->nbits + (uint64_t)br->bytes_left * 8u;
}

/* ------------------------------------------------------------------ */
/* Verification context: digest + data CRC state + reusable output     */
/* buffer + path tables.                                               */
/* ------------------------------------------------------------------ */
typedef struct {
    uint64_t digest;
    uint32_t crc;
    uint8_t *out;
    size_t   out_cap;
    StrMap   paths;     /* full canonical name -> entry type */
    StrMap   prefixes;  /* every declared directory prefix (val=1) */
} VerifyCtx;

static void feed_raw(VerifyCtx *cx, const uint8_t *p, size_t n) {
    cx->digest = fnv_update(cx->digest, p, n);
    cx->crc = crc32_update(cx->crc, p, n);
}

static int out_ensure(VerifyCtx *cx, size_t need) {
    if (cx->out_cap >= need) return 0;
    size_t cap = cx->out_cap ? cx->out_cap : 4096;
    while (cap < need) {
        if (cap > MAX_RAW_ENTRY || cap > (size_t)-1 / 2u) return -1;
        cap *= 2u;
    }
    uint8_t *p = (uint8_t *)realloc(cx->out, cap);
    if (!p) return -1;
    cx->out = p;
    cx->out_cap = cap;
    return 0;
}

/* Strict BITPACK_LZ decoder.  Returns NULL on success or a static
 * error code.  Overlapping matches are expanded byte-by-byte (the
 * spec-mandated recurrence), never via overlapping memcpy. */
static const char *bitpack_decode(BitReader *br, uint8_t *out, size_t raw_len,
                                  VerifyCtx *cx) {
    size_t op = 0;
    while (op < raw_len) {
        uint32_t flag = br_read(br, 1);
        if (br->err) return "TRUNCATED_BITSTREAM";

        if (flag == 0) {
            uint32_t v = br_read(br, 8);
            if (br->err) return "TRUNCATED_BITSTREAM";
            out[op] = (uint8_t)v;
            feed_raw(cx, out + op, 1);
            op++;
        } else {
            uint32_t lc = br_read(br, 4);
            uint32_t dc = br_read(br, 10);
            if (br->err) return "TRUNCATED_BITSTREAM";

            size_t mlen = (size_t)lc + 3u;   /* 3..18 */
            size_t dist = (size_t)dc + 1u;  /* 1..1024 */

            if (dist > op) return "BAD_DISTANCE";
            if (mlen > raw_len - op) return "OUTPUT_OVERFLOW";

            /* D < M overlaps: each byte is copied from the already
             * produced window, one at a time. */
            for (size_t k = 0; k < mlen; ++k)
                out[op + k] = out[op - dist + k];
            feed_raw(cx, out + op, mlen);
            op += mlen;
        }
    }

    /* Exactly raw_len output bytes produced: only <=7 zero padding
     * bits may remain in the final byte; no extra whole bytes. */
    uint64_t rem = br_remaining_bits(br);
    if (rem > 7u) return "EXTRA_TAIL_BYTES";
    if (rem != 0) {
        uint32_t pad = br_read(br, (int)rem);
        if (br->err) return "TRUNCATED_BITSTREAM";
        if (pad != 0) return "BAD_TAIL_BITS";
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Streaming verifier                                                  */
/* ------------------------------------------------------------------ */
static int cmd_verify(const char *path, int bench_mode) {
    double t0 = now_sec();

    FILE *fp = fopen(path, "rb");
    if (!fp) { emit_error("IO_ERROR", 0); return 1; }

    struct stat st;
    if (fstat(fileno(fp), &st) != 0 || !S_ISREG(st.st_mode)) {
        fclose(fp);
        emit_error("IO_ERROR", 0);
        return 1;
    }
    if (st.st_size < (off_t)FILE_HDR_SIZE) {
        fclose(fp);
        emit_error("TRUNCATED", 0);
        return 1;
    }
    size_t fsz = (size_t)st.st_size;

    uint8_t fh[FILE_HDR_SIZE];
    if (fread(fh, 1, FILE_HDR_SIZE, fp) != FILE_HDR_SIZE) {
        fclose(fp);
        emit_error("TRUNCATED", 0);
        return 1;
    }
    if (memcmp(fh, ARK_MAGIC, 4) != 0 || rd_u16(fh + 4) != ARK_VERSION) {
        fclose(fp);
        emit_error("BAD_HEADER", 0);
        return 1;
    }
    if (crc32_calc(fh, 12) != rd_u32(fh + 12)) {
        fclose(fp);
        emit_error("BAD_HDR_CRC", 0);
        return 1;
    }
    if (rd_u16(fh + 6) != 0) {
        fclose(fp);
        emit_error("BAD_FLAGS", 0);
        return 1;
    }
    uint32_t entries = rd_u32(fh + 8);

    VerifyCtx cx;
    memset(&cx, 0, sizeof(cx));
    cx.digest = FNV_OFFSET;
    if (!map_init(&cx.paths, 256) || !map_init(&cx.prefixes, 256)) {
        map_free(&cx.paths);
        map_free(&cx.prefixes);
        fclose(fp);
        emit_error("OUT_OF_MEMORY", 0);
        return 1;
    }
    uint8_t *chunk = (uint8_t *)malloc(IO_CHUNK_SIZE);
    if (!chunk) {
        map_free(&cx.paths);
        map_free(&cx.prefixes);
        fclose(fp);
        emit_error("OUT_OF_MEMORY", 0);
        return 1;
    }

    size_t off = FILE_HDR_SIZE; /* logical offset of next byte */
    uint64_t total_bytes = 0;
    const char *err = NULL;
    size_t err_off = 0;

    for (uint32_t e = 0; e < entries && err == NULL; ++e) {
        size_t hdr_off = off;
        uint8_t h[ENTRY_HDR_SIZE];

        if (fread(h, 1, ENTRY_HDR_SIZE, fp) != ENTRY_HDR_SIZE) {
            err = "TRUNCATED_ENTRY";
            err_off = hdr_off;
            break;
        }
        off += ENTRY_HDR_SIZE;
        size_t body_off = off;

        /* Entry header integrity and reserved fields. */
        if (crc32_calc(h, 124) != rd_u32(h + META_CRC_OFF)) {
            err = "BAD_META_CRC"; err_off = hdr_off; break;
        }
        if (rd_u32(h + RESV32_OFF) != 0 || rd_u16(h + PAD_OFF) != 0) {
            err = "BAD_RESERVED"; err_off = hdr_off; break;
        }

        size_t nlen = 0, llen = 0;
        const char *ec = name_field_check(h + NAME_OFF, &nlen);
        if (ec != NULL) { err = ec; err_off = hdr_off; break; }
        ec = link_field_length(h + LINK_OFF, &llen);
        if (ec != NULL) { err = ec; err_off = hdr_off; break; }

        uint32_t rlen = 0;
        ec = octal_size_check(h + OCTAL_OFF, &rlen);
        if (ec != NULL) { err = ec; err_off = hdr_off; break; }

        uint32_t clen = rd_u32(h + COMP_OFF);
        uint8_t method = h[METHOD_OFF];
        uint8_t type = h[TYPE_OFF];
        uint32_t data_crc_stored = rd_u32(h + DATA_CRC_OFF);

        if (method != 0 && method != 1) {
            err = "BAD_METHOD"; err_off = body_off; break;
        }
        if (type != TYPE_REG && type != TYPE_SYMLINK && type != TYPE_DIR) {
            err = "BAD_TYPE"; err_off = hdr_off; break;
        }

        /* Type-specific structural invariants. */
        if (type == TYPE_DIR || type == TYPE_SYMLINK) {
            if (rlen != 0 || clen != 0 || method != 0) {
                err = "BAD_ENTRY_LAYOUT"; err_off = hdr_off; break;
            }
        }
        if (method == 0 && clen != rlen) {
            err = "BAD_STORE_LENGTH"; err_off = body_off; break;
        }

        /* Size caps: per-entry 4 MiB and cumulative 32 MiB bomb guard.
         * The cumulative limit applies to declared raw sizes, so a
         * bomb is rejected before any body decompression work. */
        if ((uint64_t)rlen > (uint64_t)MAX_RAW_ENTRY) {
            err = "SIZE_TOO_LARGE"; err_off = hdr_off; break;
        }
        if (total_bytes + (uint64_t)rlen > (uint64_t)MAX_TOTAL_RAW) {
            err = "TOTAL_SIZE_EXCEEDED"; err_off = hdr_off; break;
        }
        total_bytes += rlen;

        /* Body must be fully present in the file. */
        if ((uint64_t)body_off + (uint64_t)clen > (uint64_t)fsz) {
            err = "TRUNCATED_BODY"; err_off = body_off; break;
        }

        /* Link field semantics. */
        if (type == TYPE_SYMLINK) {
            ec = link_target_check(h + NAME_OFF, nlen, h + LINK_OFF, llen);
            if (ec != NULL) { err = ec; err_off = hdr_off; break; }
        } else {
            for (size_t i = 0; i < LINK_FIELD_SIZE; ++i) {
                if (h[LINK_OFF + i] != 0) {
                    err = "BAD_LINK_FIELD"; err_off = hdr_off; break;
                }
            }
            if (err != NULL) break;
        }

        /* Duplicate path and file/directory parent conflicts, checked
         * independently of entry order via the path + prefix tables. */
        uint8_t prev_type = 0;
        if (map_get(&cx.paths, h + NAME_OFF, (uint32_t)nlen, &prev_type)) {
            err = "DUP_NAME"; err_off = body_off; break;
        }

        uint8_t pref[NAME_FIELD_SIZE + 1];
        size_t plen = 0;
        size_t si = 0;
        while (si < nlen) {
            size_t sj = si;
            while (sj < nlen && h[NAME_OFF + sj] != '/') sj++;
            size_t seg = sj - si;
            if (plen > 0) pref[plen++] = '/';
            memcpy(pref + plen, h + NAME_OFF + si, seg);
            plen += seg;

            if (sj < nlen) {
                /* `pref` is a proper prefix (a parent path). */
                uint8_t pt = 0;
                if (map_get(&cx.paths, pref, (uint32_t)plen, &pt) &&
                    pt != TYPE_DIR) {
                    err = "PATH_CONFLICT"; err_off = hdr_off; break;
                }
                if (map_put(&cx.prefixes, pref, (uint32_t)plen, 1u) != 0) {
                    err = "OUT_OF_MEMORY"; err_off = hdr_off; break;
                }
            }
            si = sj + 1;
        }
        if (err != NULL) break;

        /* A non-directory entry cannot sit at a path that already has
         * children declared by earlier entries. */
        if (type != TYPE_DIR &&
            map_get(&cx.prefixes, h + NAME_OFF, (uint32_t)nlen, NULL)) {
            err = "PATH_CONFLICT"; err_off = hdr_off; break;
        }
        if (map_put(&cx.paths, h + NAME_OFF, (uint32_t)nlen, type) != 0) {
            err = "OUT_OF_MEMORY"; err_off = hdr_off; break;
        }

        /* Digest prefix, exactly in the mandated feeding order.  The
         * raw content is appended while the body is processed below. */
        uint8_t nul = 0;
        cx.digest = fnv_update(cx.digest, &type, 1);
        cx.digest = fnv_update(cx.digest, h + NAME_OFF, nlen);
        cx.digest = fnv_update(cx.digest, &nul, 1);
        cx.digest = fnv_update(cx.digest, h + LINK_OFF, llen);
        cx.digest = fnv_update(cx.digest, &nul, 1);
        uint8_t rb[4];
        wr_u32(rb, rlen);
        cx.digest = fnv_update(cx.digest, rb, 4);

        /* Stream the body, feeding CRC32 + FNV over raw bytes. */
        cx.crc = CRC_INIT_STATE;
        const char *berr = NULL;

        if (method == 0) {
            size_t remaining = clen;
            while (remaining > 0) {
                size_t want = remaining < IO_CHUNK_SIZE ? remaining : IO_CHUNK_SIZE;
                size_t got = fread(chunk, 1, want, fp);
                if (got == 0) { berr = "TRUNCATED_BODY"; break; }
                feed_raw(&cx, chunk, got);
                remaining -= got;
            }
        } else {
            if (out_ensure(&cx, rlen) != 0) {
                err = "OUT_OF_MEMORY"; err_off = body_off; break;
            }
            BitReader br;
            br_init(&br, fp, clen);
            berr = bitpack_decode(&br, cx.out, rlen, &cx);
        }

        if (berr != NULL) { err = berr; err_off = body_off; break; }

        if (crc32_final(cx.crc) != data_crc_stored) {
            err = "BAD_DATA_CRC"; err_off = body_off; break;
        }

        off += clen;
    }

    /* No trailing bytes after the declared entries. */
    if (err == NULL && off != fsz) {
        err = "TRAILING_DATA";
        err_off = off;
    }

    double sec = now_sec() - t0;
    uint64_t rss = get_max_rss();

    if (err != NULL) {
        emit_error(err, err_off);
        free(chunk);
        free(cx.out);
        map_free(&cx.paths);
        map_free(&cx.prefixes);
        fclose(fp);
        return 1;
    }

    if (bench_mode) {
        double mb_s = sec > 0.0
            ? ((double)total_bytes / (1024.0 * 1024.0)) / sec : 0.0;
        printf("{\"ok\":true,\"entries\":%u,\"total_bytes\":%llu,\"digest\":\"%016llx\","
               "\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
               entries, (unsigned long long)total_bytes,
               (unsigned long long)cx.digest, sec, mb_s,
               (unsigned long long)rss);
    } else {
        printf("{\"ok\":true,\"entries\":%u,\"total_bytes\":%llu,\"digest\":\"%016llx\","
               "\"seconds\":%.4f,\"max_rss\":%llu}\n",
               entries, (unsigned long long)total_bytes,
               (unsigned long long)cx.digest, sec,
               (unsigned long long)rss);
    }

    free(chunk);
    free(cx.out);
    map_free(&cx.paths);
    map_free(&cx.prefixes);
    fclose(fp);
    return 0;
}

/* ------------------------------------------------------------------ */
/* Generator (unchanged ARK3 wire format / digest semantics)           */
/* ------------------------------------------------------------------ */
typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
    uint64_t bitbuf;
    int nbits;
} BitWriter;

static void bw_push_byte(BitWriter *bw, uint8_t b) {
    if (bw->len == bw->cap) {
        size_t new_cap = bw->cap ? bw->cap * 2u : 1024u;
        uint8_t *nd = (uint8_t *)realloc(bw->data, new_cap);
        if (!nd) {
            return;
        }
        bw->data = nd;
        bw->cap = new_cap;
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
            uint32_t h = (((uint32_t)in[pos] << 7) ^
                          ((uint32_t)in[pos + 1] << 3) ^
                          in[pos + 2]) & 2047u;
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

static void write_entry_hdr(FILE *fp, const char *name, const char *link,
                            uint32_t raw_sz, uint32_t comp_sz, uint8_t method,
                            uint8_t type, uint32_t dcrc) {
    uint8_t h[ENTRY_HDR_SIZE];
    memset(h, 0, sizeof(h));
    size_t nl = strlen(name);
    if (nl > NAME_FIELD_SIZE) nl = NAME_FIELD_SIZE;
    memcpy(h, name, nl);
    if (link && link[0]) {
        size_t ll = strlen(link);
        if (ll > LINK_FIELD_SIZE) ll = LINK_FIELD_SIZE;
        memcpy(h + LINK_OFF, link, ll);
    }
    snprintf((char *)(h + OCTAL_OFF), OCTAL_FIELD_SIZE, "%011o", raw_sz);
    wr_u32(h + COMP_OFF, comp_sz);
    h[METHOD_OFF] = method;
    h[TYPE_OFF] = type;
    wr_u16(h + PAD_OFF, 0);
    wr_u32(h + DATA_CRC_OFF, dcrc);
    wr_u32(h + RESV32_OFF, 0);
    wr_u32(h + META_CRC_OFF, crc32_calc(h, 124));
    fwrite(h, 1, ENTRY_HDR_SIZE, fp);
}

static int cmd_gen(const char *path, uint32_t files, uint64_t seed) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint32_t dirs = 20;
    uint32_t links = files / 20;
    uint32_t total_entries = dirs + files + links;

    uint8_t hdr[FILE_HDR_SIZE];
    memcpy(hdr, ARK_MAGIC, 4);
    wr_u16(hdr + 4, ARK_VERSION);
    wr_u16(hdr + 6, 0);
    wr_u32(hdr + 8, total_entries);
    wr_u32(hdr + 12, crc32_calc(hdr, 12));
    fwrite(hdr, 1, FILE_HDR_SIZE, fp);

    for (uint32_t d = 0; d < dirs; ++d) {
        char dn[64];
        snprintf(dn, sizeof(dn), "pkg_%02u", d);
        write_entry_hdr(fp, dn, "", 0, 0, 0, TYPE_DIR,
                        crc32_calc((const uint8_t *)"", 0));
    }

    uint64_t total_raw = 0;
    uint8_t *raw = (uint8_t *)malloc(16384);
    if (!raw) { fclose(fp); return 1; }
    for (uint32_t f = 0; f < files; ++f) {
        char fn[64];
        snprintf(fn, sizeof(fn), "pkg_%02u/mod_%04u.dat", f % dirs, f);
        uint32_t rlen = 10240 + (uint32_t)(lcg(&seed) % 2048);
        for (uint32_t i = 0; i < rlen; ++i) {
            if (i % 64 < 24) raw[i] = (uint8_t)('A' + (f % 26));
            else raw[i] = (uint8_t)((i * 13u + f * 7u) & 0x7Fu);
        }
        uint8_t method = (f % 4 == 0) ? 0 : 1;
        uint32_t dcrc = crc32_calc(raw, rlen);
        if (method == 1) {
            BitWriter bw;
            memset(&bw, 0, sizeof(bw));
            bitpack_compress(raw, rlen, &bw);
            write_entry_hdr(fp, fn, "", rlen, (uint32_t)bw.len, 1, TYPE_REG, dcrc);
            fwrite(bw.data, 1, bw.len, fp);
            free(bw.data);
        } else {
            write_entry_hdr(fp, fn, "", rlen, rlen, 0, TYPE_REG, dcrc);
            fwrite(raw, 1, rlen, fp);
        }
        total_raw += rlen;
    }
    free(raw);

    for (uint32_t l = 0; l < links; ++l) {
        char ln[64], tgt[32];
        snprintf(ln, sizeof(ln), "pkg_%02u/link_%04u", l % dirs, l);
        snprintf(tgt, sizeof(tgt), "mod_%04u.dat", l);
        write_entry_hdr(fp, ln, tgt, 0, 0, 0, TYPE_SYMLINK,
                        crc32_calc((const uint8_t *)"", 0));
    }
    fclose(fp);
    printf("{\"ok\":true,\"path\":\"%s\",\"entries\":%u,\"total_bytes\":%llu}\n",
           path, total_entries, (unsigned long long)total_raw);
    return 0;
}

int main(int argc, char **argv) {
    crc32_init_table();
    if (argc < 2) return 2;
    if (strcmp(argv[1], "gen") == 0) {
        if (argc != 5) return 2;
        return cmd_gen(argv[2], (uint32_t)strtoul(argv[3], NULL, 10),
                       (uint64_t)strtoull(argv[4], NULL, 10));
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
