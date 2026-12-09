#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/stat.h>

#define FNV_OFFSET UINT64_C(0xcbf29ce484222325)
#define FNV_PRIME  UINT64_C(0x100000001b3)

#define TYPE_COUNT_MAX     65536u
#define FUNC_COUNT_MAX     65536u
#define EXPORT_COUNT_MAX   65536u
#define NAME_MAX           255u
#define BODY_SIZE_MAX      (4u * 1024u * 1024u)
#define ZDATA_RAW_MAX      (4u * 1024u * 1024u)
#define ZDATA_COMP_MAX     (8u * 1024u * 1024u)
#define ZDATA_TOTAL_MAX    (64ull * 1024u * 1024u)
#define LZ_WINDOW          32768u
#define LZ_MASK            (LZ_WINDOW - 1u)
#define READ_BUF_SIZE      65536u

typedef enum {
    ERR_OK = 0,
    ERR_TRUNCATED,
    ERR_BAD_MAGIC,
    ERR_BAD_VERSION,
    ERR_BAD_LEB,
    ERR_NON_CANONICAL,
    ERR_BAD_SECTION,
    ERR_BAD_SECTION_ORDER,
    ERR_BAD_TYPE,
    ERR_BAD_INDEX,
    ERR_BAD_LIMITS,
    ERR_BAD_EXPORT,
    ERR_DUPLICATE_EXPORT,
    ERR_FUNC_BODY_MISMATCH,
    ERR_BAD_CODE,
    ERR_BOMB_LIMIT,
    ERR_BAD_BITSTREAM,
    ERR_BAD_CRC,
    ERR_IO
} Error;

static const char *error_string(Error e) {
    switch (e) {
        case ERR_OK: return "OK";
        case ERR_TRUNCATED: return "TRUNCATED";
        case ERR_BAD_MAGIC: return "BAD_MAGIC";
        case ERR_BAD_VERSION: return "BAD_VERSION";
        case ERR_BAD_LEB: return "BAD_LEB128";
        case ERR_NON_CANONICAL: return "NON_CANONICAL";
        case ERR_BAD_SECTION: return "BAD_SECTION";
        case ERR_BAD_SECTION_ORDER: return "BAD_SECTION_ORDER";
        case ERR_BAD_TYPE: return "BAD_TYPE";
        case ERR_BAD_INDEX: return "BAD_INDEX";
        case ERR_BAD_LIMITS: return "BAD_LIMITS";
        case ERR_BAD_EXPORT: return "BAD_EXPORT";
        case ERR_DUPLICATE_EXPORT: return "DUPLICATE_EXPORT";
        case ERR_FUNC_BODY_MISMATCH: return "FUNC_BODY_MISMATCH";
        case ERR_BAD_CODE: return "BAD_CODE";
        case ERR_BOMB_LIMIT: return "BOMB_LIMIT";
        case ERR_BAD_BITSTREAM: return "BAD_BITSTREAM";
        case ERR_BAD_CRC: return "BAD_CRC";
        case ERR_IO: return "IO_ERROR";
    }
    return "BAD_SECTION";
}

static uint32_t crc_table[256];

static void crc32_init(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++)
            c = (c & 1U) ? (c >> 1) ^ 0xEDB88320U : (c >> 1);
        crc_table[i] = c;
    }
}

typedef struct {
    uint32_t crc;
} Crc32;

static inline void crc32_begin(Crc32 *c) { c->crc = 0xFFFFFFFFU; }

static inline void crc32_byte(Crc32 *c, uint8_t b) {
    c->crc = crc_table[(c->crc ^ b) & 0xFFU] ^ (c->crc >> 8);
}

static inline uint32_t crc32_finish(const Crc32 *c) {
    return c->crc ^ 0xFFFFFFFFU;
}

static uint32_t crc32_buffer(const uint8_t *d, size_t n) {
    Crc32 c;
    crc32_begin(&c);
    for (size_t i = 0; i < n; i++) crc32_byte(&c, d[i]);
    return crc32_finish(&c);
}

static inline uint64_t fnv1a_byte(uint64_t h, uint8_t b) {
    return (h ^ (uint64_t)b) * FNV_PRIME;
}

static uint64_t fnv1a_buffer(uint64_t h, const uint8_t *b, size_t n) {
    for (size_t i = 0; i < n; i++) h = fnv1a_byte(h, b[i]);
    return h;
}

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static void write_uleb(FILE *f, uint32_t v) {
    do {
        uint8_t b = (uint8_t)(v & 0x7FU);
        v >>= 7;
        if (v) b |= 0x80U;
        fputc(b, f);
    } while (v);
}

/* Streaming byte source.  The parser never needs the whole module in memory. */
typedef struct Reader {
    FILE *fp;
    uint8_t buf[READ_BUF_SIZE];
    size_t head;
    size_t tail;
    uint64_t logical_pos;

    uint64_t hash;
    int hash_on;

    /* Current section payload boundary. */
    size_t sec_left;
    /* Optional current Code body boundary. */
    size_t body_left;
    int body_limit;
} Reader;

static void reader_init(Reader *r, FILE *fp) {
    memset(r, 0, sizeof(*r));
    r->fp = fp;
}

static int reader_refill(Reader *r) {
    if (r->head < r->tail) return 0;
    size_t n = fread(r->buf, 1, sizeof(r->buf), r->fp);
    r->head = 0;
    r->tail = n;
    return n == 0 ? -1 : 0;
}

static inline int rd_get(Reader *r, uint8_t *out) {
    if (r->head >= r->tail && reader_refill(r) != 0) return -1;
    uint8_t b = r->buf[r->head++];
    r->logical_pos++;
    if (r->hash_on) r->hash = fnv1a_byte(r->hash, b);
    *out = b;
    return 0;
}

static int rd_read(Reader *r, uint8_t *dst, size_t n) {
    while (n != 0) {
        if (r->head >= r->tail && reader_refill(r) != 0) return -1;
        size_t avail = r->tail - r->head;
        if (avail > n) avail = n;
        memcpy(dst, r->buf + r->head, avail);
        if (r->hash_on) r->hash = fnv1a_buffer(r->hash, dst, avail);
        r->head += avail;
        dst += avail;
        n -= avail;
        r->logical_pos += avail;
    }
    return 0;
}

static inline int sec_get(Reader *r, uint8_t *out) {
    if (r->sec_left == 0) return -1;
    if (rd_get(r, out) != 0) return -1;
    r->sec_left--;
    return 0;
}

static int sec_read(Reader *r, uint8_t *dst, size_t n) {
    if (n > r->sec_left) return -1;
    if (rd_read(r, dst, n) != 0) return -1;
    r->sec_left -= n;
    return 0;
}

static int sec_skip(Reader *r, size_t n) {
    if (n > r->sec_left) return -1;
    uint8_t tmp[4096];
    while (n != 0) {
        size_t k = n < sizeof(tmp) ? n : sizeof(tmp);
        if (sec_read(r, tmp, k) != 0) return -1;
        n -= k;
    }
    return 0;
}

static inline int body_get(Reader *r, uint8_t *out) {
    if (!r->body_limit || r->body_left == 0) return -1;
    if (sec_get(r, out) != 0) return -1;
    r->body_left--;
    return 0;
}

typedef int (*ByteGetter)(void *ctx, uint8_t *out);

static int rd_get_cb(void *ctx, uint8_t *out) {
    return rd_get((Reader *)ctx, out);
}

static int sec_get_cb(void *ctx, uint8_t *out) {
    return sec_get((Reader *)ctx, out);
}

static int body_get_cb(void *ctx, uint8_t *out) {
    return body_get((Reader *)ctx, out);
}

/* Strict canonical unsigned 32-bit LEB128. */
static Error uleb_read_get(ByteGetter get, void *ctx, uint32_t *out) {
    uint32_t value = 0;

    for (unsigned i = 0; i < 5; i++) {
        uint8_t b;
        if (get(ctx, &b) != 0) return ERR_BAD_LEB;

        if (i == 4) {
            /* A fifth byte may only carry the low four bits and must terminate. */
            if ((b & 0x80U) != 0 || b > 0x0FU) return ERR_BAD_LEB;
            value |= (uint32_t)(b & 0x0FU) << 28;
            if (b == 0x00U) return ERR_NON_CANONICAL;
            *out = value;
            return ERR_OK;
        }

        value |= (uint32_t)(b & 0x7FU) << (7U * i);
        if ((b & 0x80U) == 0) {
            if (i != 0 && b == 0x00U) return ERR_NON_CANONICAL;
            *out = value;
            return ERR_OK;
        }
    }
    return ERR_BAD_LEB;
}

static int utf8_valid(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80U) {
            i++;
            continue;
        }

        size_t need;
        uint32_t codepoint;
        if (c >= 0xC2U && c <= 0xDFU) {
            need = 2;
            codepoint = (uint32_t)(c & 0x1FU);
        } else if (c >= 0xE0U && c <= 0xEFU) {
            need = 3;
            codepoint = (uint32_t)(c & 0x0FU);
        } else if (c >= 0xF0U && c <= 0xF4U) {
            need = 4;
            codepoint = (uint32_t)(c & 0x07U);
        } else {
            return 0;
        }

        if (i + need > n) return 0;
        for (size_t j = 1; j < need; j++) {
            uint8_t cont = s[i + j];
            if ((cont & 0xC0U) != 0x80U) return 0;
            codepoint = (codepoint << 6) | (uint32_t)(cont & 0x3FU);
        }

        if ((need == 3 && codepoint < 0x800U) ||
            (need == 4 && codepoint < 0x10000U) ||
            codepoint > 0x10FFFFU) {
            return 0;
        }
        if (c == 0xE0U && s[i + 1] < 0xA0U) return 0;
        if (c == 0xEDU && s[i + 1] > 0x9FU) return 0;
        if (c == 0xF0U && s[i + 1] < 0x90U) return 0;
        if (c == 0xF4U && s[i + 1] > 0x8FU) return 0;

        i += need;
    }
    return 1;
}

typedef struct Module {
    uint32_t types;
    uint32_t funcs;
    uint32_t mems;
    uint32_t exports;
    uint64_t zdata_bytes;
    uint64_t digest;
    int last_standard_id;
    int code_seen;
    const char *path;
} Module;

/*
 * Bounded export-name set.  Names remain in the input file; only a fixed-size
 * open-addressed hash table plus name location is resident.  Hash matches are
 * compared byte-for-byte against the original name.
 */
typedef struct ExportSlot {
    uint64_t hash;
    uint64_t offset;
    uint32_t len;
} ExportSlot;

typedef struct ExportSet {
    ExportSlot *slots;
    size_t capacity;
    FILE *compare;
} ExportSet;

static Error export_set_init(ExportSet *es, const char *path, uint32_t count) {
    memset(es, 0, sizeof(*es));
    if (count == 0) return ERR_OK;

    size_t capacity = 4;
    while (capacity < (size_t)count * 2U) capacity <<= 1;

    es->slots = calloc(capacity, sizeof(ExportSlot));
    if (es->slots == NULL) return ERR_IO;
    es->capacity = capacity;

    es->compare = fopen(path, "rb");
    if (es->compare == NULL) {
        free(es->slots);
        es->slots = NULL;
        return ERR_IO;
    }
    return ERR_OK;
}

static void export_set_free(ExportSet *es) {
    if (es == NULL) return;
    if (es->compare != NULL) fclose(es->compare);
    free(es->slots);
    memset(es, 0, sizeof(*es));
}

static Error export_set_insert(ExportSet *es, const uint8_t *name, uint32_t len,
                               uint64_t offset, uint64_t hash) {
    if (es->slots == NULL) return ERR_OK;

    size_t mask = es->capacity - 1U;
    size_t pos = (size_t)(hash & (uint64_t)mask);

    for (size_t probes = 0; probes < es->capacity; probes++) {
        ExportSlot *slot = &es->slots[pos];

        if (slot->offset == 0) {
            slot->hash = hash;
            slot->offset = offset;
            slot->len = len;
            return ERR_OK;
        }

        if (slot->hash == hash && slot->len == len) {
            uint8_t previous[NAME_MAX];
            if (fseek(es->compare, (long)slot->offset, SEEK_SET) != 0)
                return ERR_IO;
            if (fread(previous, 1, len, es->compare) != len)
                return ERR_IO;
            if (memcmp(previous, name, len) == 0)
                return ERR_DUPLICATE_EXPORT;
        }

        pos = (pos + 1U) & mask;
    }
    return ERR_BAD_EXPORT;
}

static int is_value_type(uint8_t t) {
    return t == 0x7FU || t == 0x7EU || t == 0x7DU || t == 0x7CU;
}

static Error parse_type(Reader *r, Module *m) {
    uint32_t count;
    Error e = uleb_read_get(sec_get_cb, r, &count);
    if (e != ERR_OK) return e;
    if (count > TYPE_COUNT_MAX) return ERR_BAD_TYPE;
    m->types = count;

    for (uint32_t i = 0; i < count; i++) {
        uint8_t form;
        if (sec_get(r, &form) != 0) return ERR_BAD_TYPE;
        if (form != 0x60U) return ERR_BAD_TYPE;

        uint32_t param_count;
        e = uleb_read_get(sec_get_cb, r, &param_count);
        if (e != ERR_OK) return e;
        for (uint32_t j = 0; j < param_count; j++) {
            uint8_t value_type;
            if (sec_get(r, &value_type) != 0) return ERR_BAD_TYPE;
            if (!is_value_type(value_type)) return ERR_BAD_TYPE;
        }

        uint32_t result_count;
        e = uleb_read_get(sec_get_cb, r, &result_count);
        if (e != ERR_OK) return e;
        for (uint32_t j = 0; j < result_count; j++) {
            uint8_t value_type;
            if (sec_get(r, &value_type) != 0) return ERR_BAD_TYPE;
            if (!is_value_type(value_type)) return ERR_BAD_TYPE;
        }
    }
    return ERR_OK;
}

static Error parse_function(Reader *r, Module *m) {
    uint32_t count;
    Error e = uleb_read_get(sec_get_cb, r, &count);
    if (e != ERR_OK) return e;
    if (count > FUNC_COUNT_MAX) return ERR_BAD_INDEX;
    m->funcs = count;

    for (uint32_t i = 0; i < count; i++) {
        uint32_t type_index;
        e = uleb_read_get(sec_get_cb, r, &type_index);
        if (e != ERR_OK) return e;
        if (type_index >= m->types) return ERR_BAD_INDEX;
    }
    return ERR_OK;
}

static Error parse_memory(Reader *r, Module *m) {
    uint32_t count;
    Error e = uleb_read_get(sec_get_cb, r, &count);
    if (e != ERR_OK) return e;
    if (count > 1U) return ERR_BAD_LIMITS;
    m->mems = count;

    if (count == 1U) {
        uint8_t flags;
        if (sec_get(r, &flags) != 0) return ERR_BAD_LIMITS;
        if (flags > 0x01U) return ERR_BAD_LIMITS;

        uint32_t minimum;
        e = uleb_read_get(sec_get_cb, r, &minimum);
        if (e != ERR_OK) return e;
        if (minimum > 65536U) return ERR_BAD_LIMITS;

        if (flags == 0x01U) {
            uint32_t maximum;
            e = uleb_read_get(sec_get_cb, r, &maximum);
            if (e != ERR_OK) return e;
            if (maximum < minimum || maximum > 65536U)
                return ERR_BAD_LIMITS;
        }
    }
    return ERR_OK;
}

static Error parse_export(Reader *r, Module *m, ExportSet *exports) {
    uint32_t count;
    Error e = uleb_read_get(sec_get_cb, r, &count);
    if (e != ERR_OK) return e;
    if (count > EXPORT_COUNT_MAX) return ERR_BAD_EXPORT;
    m->exports = count;

    e = export_set_init(exports, m->path, count);
    if (e != ERR_OK) return e;

    for (uint32_t i = 0; i < count; i++) {
        uint32_t name_len;
        e = uleb_read_get(sec_get_cb, r, &name_len);
        if (e != ERR_OK) return e;
        if (name_len < 1U || name_len > NAME_MAX) return ERR_BAD_EXPORT;

        uint8_t name[NAME_MAX];
        uint64_t name_offset = r->logical_pos;
        if (sec_read(r, name, (size_t)name_len) != 0)
            return ERR_BAD_EXPORT;
        if (!utf8_valid(name, (size_t)name_len)) return ERR_BAD_EXPORT;

        uint8_t kind;
        if (sec_get(r, &kind) != 0) return ERR_BAD_EXPORT;
        if (kind != 0x00U && kind != 0x02U) return ERR_BAD_EXPORT;

        uint32_t index;
        e = uleb_read_get(sec_get_cb, r, &index);
        if (e != ERR_OK) return e;

        if (kind == 0x00U) {
            if (index >= m->funcs) return ERR_BAD_INDEX;
        } else {
            if (index >= m->mems) return ERR_BAD_INDEX;
        }

        uint64_t name_hash = fnv1a_buffer(FNV_OFFSET, name, (size_t)name_len);
        e = export_set_insert(exports, name, name_len, name_offset, name_hash);
        if (e != ERR_OK) return e;
    }
    return ERR_OK;
}

static Error parse_code(Reader *r, Module *m) {
    uint32_t body_count;
    Error e = uleb_read_get(sec_get_cb, r, &body_count);
    if (e != ERR_OK) return e;
    if (body_count != m->funcs) return ERR_FUNC_BODY_MISMATCH;
    m->code_seen = 1;

    for (uint32_t i = 0; i < body_count; i++) {
        uint32_t body_size;
        e = uleb_read_get(sec_get_cb, r, &body_size);
        if (e != ERR_OK) return e;
        if (body_size < 2U || body_size > BODY_SIZE_MAX)
            return ERR_BAD_CODE;
        if ((size_t)body_size > r->sec_left) return ERR_BAD_CODE;

        r->body_limit = 1;
        r->body_left = (size_t)body_size;

        uint32_t local_group_count;
        e = uleb_read_get(body_get_cb, r, &local_group_count);
        if (e != ERR_OK) return e;

        for (uint32_t g = 0; g < local_group_count; g++) {
            uint32_t local_count;
            e = uleb_read_get(body_get_cb, r, &local_count);
            if (e != ERR_OK) return e;
            (void)local_count;

            uint8_t value_type;
            if (body_get(r, &value_type) != 0) return ERR_BAD_CODE;
            if (!is_value_type(value_type)) return ERR_BAD_CODE;
        }

        if (r->body_left == 0) return ERR_BAD_CODE;

        uint8_t last_byte = 0;
        while (r->body_left != 0) {
            uint8_t instruction_byte;
            if (body_get(r, &instruction_byte) != 0) return ERR_BAD_CODE;
            last_byte = instruction_byte;
        }
        if (last_byte != 0x0BU) return ERR_BAD_CODE;

        r->body_limit = 0;
    }
    return ERR_OK;
}

static inline void zdata_emit(uint8_t *window, size_t out_pos, Crc32 *crc,
                              uint64_t *digest, uint8_t b) {
    window[out_pos & LZ_MASK] = b;
    crc32_byte(crc, b);
    *digest = fnv1a_byte(*digest, b);
}

static Error parse_zdata(Reader *r, Module *m) {
    uint8_t header[12];
    if (sec_read(r, header, sizeof(header)) != 0) return ERR_BAD_BITSTREAM;

    uint32_t raw_len = read_u32_le(header);
    uint32_t comp_len = read_u32_le(header + 4);
    uint32_t expected_crc = read_u32_le(header + 8);

    if (raw_len > ZDATA_RAW_MAX) return ERR_BOMB_LIMIT;
    if (comp_len > ZDATA_COMP_MAX) return ERR_BOMB_LIMIT;
    if (m->zdata_bytes + (uint64_t)raw_len > ZDATA_TOTAL_MAX)
        return ERR_BOMB_LIMIT;
    if ((size_t)comp_len != r->sec_left) return ERR_BAD_BITSTREAM;

    uint8_t window[LZ_WINDOW];
    Crc32 crc;
    crc32_begin(&crc);

    size_t in_pos = 0;
    size_t out_pos = 0;

    while (in_pos < comp_len) {
        uint8_t tag;
        if (sec_get(r, &tag) != 0) return ERR_BAD_BITSTREAM;
        in_pos++;

        if (tag < 0x80U) {
            size_t literal_len = (size_t)tag + 1U;
            if (literal_len > comp_len - in_pos) return ERR_BAD_BITSTREAM;
            if (out_pos + literal_len > raw_len) return ERR_BAD_BITSTREAM;

            for (size_t k = 0; k < literal_len; k++) {
                uint8_t b;
                if (sec_get(r, &b) != 0) return ERR_BAD_BITSTREAM;
                in_pos++;
                zdata_emit(window, out_pos, &crc, &m->digest, b);
                out_pos++;
            }
        } else {
            if (comp_len - in_pos < 2U) return ERR_BAD_BITSTREAM;

            uint8_t dist_hi, dist_lo;
            if (sec_get(r, &dist_hi) != 0 || sec_get(r, &dist_lo) != 0)
                return ERR_BAD_BITSTREAM;
            in_pos += 2;

            size_t distance = ((size_t)dist_hi << 8) | (size_t)dist_lo;
            if (distance < 1U || distance > LZ_WINDOW || distance > out_pos)
                return ERR_BAD_BITSTREAM;

            size_t match_len = (size_t)(tag & 0x7FU) + 3U;
            if (out_pos + match_len > raw_len) return ERR_BAD_BITSTREAM;

            for (size_t k = 0; k < match_len; k++) {
                size_t source = (out_pos - distance) & LZ_MASK;
                uint8_t b = window[source];
                zdata_emit(window, out_pos, &crc, &m->digest, b);
                out_pos++;
            }
        }
    }

    if (in_pos != comp_len || out_pos != raw_len || r->sec_left != 0)
        return ERR_BAD_BITSTREAM;
    if (crc32_finish(&crc) != expected_crc) return ERR_BAD_CRC;

    m->zdata_bytes += raw_len;
    return ERR_OK;
}

static Error parse_custom(Reader *r, Module *m) {
    uint32_t name_len;
    Error e = uleb_read_get(sec_get_cb, r, &name_len);
    if (e != ERR_OK) return e;
    if (name_len < 1U || name_len > NAME_MAX) return ERR_BAD_SECTION;

    uint8_t name[NAME_MAX];
    if (sec_read(r, name, (size_t)name_len) != 0) return ERR_BAD_SECTION;
    if (!utf8_valid(name, (size_t)name_len)) return ERR_BAD_SECTION;

    if (name_len == 5U && memcmp(name, "zdata", 5) == 0) {
        /* Compressed bytes are not part of the output FNV digest. */
        r->hash_on = 0;
        return parse_zdata(r, m);
    }

    if (sec_skip(r, r->sec_left) != 0) return ERR_BAD_SECTION;
    return ERR_OK;
}

static Error parse_section(Reader *r, uint8_t section_id, Module *m,
                           ExportSet *exports) {
    switch (section_id) {
        case 0:  return parse_custom(r, m);
        case 1:  return parse_type(r, m);
        case 3:  return parse_function(r, m);
        case 5:  return parse_memory(r, m);
        case 7:  return parse_export(r, m, exports);
        case 10: return parse_code(r, m);
        default: return ERR_BAD_SECTION;
    }
}

typedef struct VerifyResult {
    int ok;
    Error error;
    uint32_t types;
    uint32_t funcs;
    uint32_t exports;
    uint64_t zdata_bytes;
    uint64_t digest;
} VerifyResult;

static int verify_path(const char *path, VerifyResult *result) {
    memset(result, 0, sizeof(*result));
    result->digest = FNV_OFFSET;

    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        result->error = ERR_IO;
        return 1;
    }

    struct stat st;
    if (fstat(fileno(f), &st) != 0) {
        fclose(f);
        result->error = ERR_IO;
        return 1;
    }

    Reader r;
    reader_init(&r, f);

    uint8_t header[8];
    if (rd_read(&r, header, sizeof(header)) != 0) {
        fclose(f);
        result->error = ERR_TRUNCATED;
        return 1;
    }
    if (memcmp(header, "\0asm", 4) != 0) {
        fclose(f);
        result->error = ERR_BAD_MAGIC;
        return 1;
    }
    if (read_u32_le(header + 4) != 1U) {
        fclose(f);
        result->error = ERR_BAD_VERSION;
        return 1;
    }

    Module m;
    memset(&m, 0, sizeof(m));
    m.digest = fnv1a_buffer(FNV_OFFSET, header, sizeof(header));
    m.last_standard_id = -1;
    m.path = path;

    ExportSet exports;
    memset(&exports, 0, sizeof(exports));

    Error err = ERR_OK;
    uint64_t file_size = (uint64_t)st.st_size;

    while (r.logical_pos < file_size) {
        uint8_t section_id;
        if (rd_get(&r, &section_id) != 0) {
            err = ERR_TRUNCATED;
            goto done;
        }

        uint32_t section_size = 0;
        err = uleb_read_get(rd_get_cb, &r, &section_size);
        if (err != ERR_OK) goto done;

        if (r.logical_pos + (uint64_t)section_size > file_size) {
            err = ERR_TRUNCATED;
            goto done;
        }

        if (section_id != 0U) {
            if (section_id != 1U && section_id != 3U && section_id != 5U &&
                section_id != 7U && section_id != 10U) {
                err = ERR_BAD_SECTION;
                goto done;
            }
            if ((int)section_id <= m.last_standard_id) {
                err = ERR_BAD_SECTION_ORDER;
                goto done;
            }
            m.last_standard_id = (int)section_id;
        }

        m.digest = fnv1a_byte(m.digest, section_id);
        r.hash = m.digest;
        r.hash_on = 1;
        r.sec_left = section_size;
        r.body_limit = 0;

        err = parse_section(&r, section_id, &m, &exports);
        if (err != ERR_OK) goto done;

        if (r.sec_left != 0) {
            err = ERR_BAD_SECTION;
            goto done;
        }
        if (r.hash_on) m.digest = r.hash;
    }

    if (m.funcs > 0 && !m.code_seen) {
        err = ERR_FUNC_BODY_MISMATCH;
        goto done;
    }

    export_set_free(&exports);
    if (fclose(f) != 0) {
        result->error = ERR_IO;
        return 1;
    }

    result->ok = 1;
    result->error = ERR_OK;
    result->types = m.types;
    result->funcs = m.funcs;
    result->exports = m.exports;
    result->zdata_bytes = m.zdata_bytes;
    result->digest = m.digest;
    return 0;

done:
    export_set_free(&exports);
    fclose(f);
    result->ok = 0;
    result->error = err;
    return 1;
}

static int cmd_verify(const char *path) {
    VerifyResult result;
    int rc = verify_path(path, &result);
    if (rc == 0) {
        printf("{\"ok\":true,\"types\":%u,\"funcs\":%u,\"exports\":%u,"
               "\"zdata_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               result.types, result.funcs, result.exports,
               (unsigned long long)result.zdata_bytes,
               (unsigned long long)result.digest);
    } else {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", error_string(result.error));
    }
    return rc;
}

static int run_bench(void) {
    const char *tmp_path = ".bench_tmp.wasm";
    FILE *f = fopen(tmp_path, "wb");
    if (f == NULL) return 1;

    static const uint8_t header[8] = {
        '\0', 'a', 's', 'm', 0x01, 0x00, 0x00, 0x00
    };
    if (fwrite(header, 1, sizeof(header), f) != sizeof(header)) {
        fclose(f);
        remove(tmp_path);
        return 1;
    }

    const uint32_t n_sections = 128;
    const uint32_t chunk = 262144U;
    uint8_t *raw = malloc(chunk);
    uint8_t *compressed = malloc((size_t)chunk + 4096U);
    if (raw == NULL || compressed == NULL) {
        free(raw);
        free(compressed);
        fclose(f);
        remove(tmp_path);
        return 1;
    }

    for (uint32_t i = 0; i < n_sections; i++) {
        uint8_t pattern[64];
        for (int k = 0; k < 64; k++)
            pattern[k] = (uint8_t)((i * 11U + (uint32_t)k * 5U) & 0xFFU);
        for (uint32_t j = 0; j < chunk; j++)
            raw[j] = pattern[j & 63U];

        uint32_t comp_len = 0;
        compressed[comp_len++] = 63U;
        memcpy(compressed + comp_len, pattern, 64);
        comp_len += 64U;

        uint32_t remaining = chunk - 64U;
        while (remaining != 0) {
            uint32_t match_len = remaining > 130U ? 130U : remaining;
            if (match_len < 3U) {
                compressed[comp_len++] = (uint8_t)(match_len - 1U);
                memcpy(compressed + comp_len, raw + (chunk - remaining), match_len);
                comp_len += match_len;
            } else {
                compressed[comp_len++] = (uint8_t)(0x80U | (match_len - 3U));
                compressed[comp_len++] = 0;
                compressed[comp_len++] = 64;
            }
            remaining -= match_len;
        }

        uint32_t crc = crc32_buffer(raw, chunk);
        uint32_t payload_size = 1U + 5U + 12U + comp_len;

        fputc(0, f);
        write_uleb(f, payload_size);
        fputc(5, f);
        fwrite("zdata", 1, 5, f);

        uint8_t zheader[12] = {
            (uint8_t)(chunk), (uint8_t)(chunk >> 8),
            (uint8_t)(chunk >> 16), (uint8_t)(chunk >> 24),
            (uint8_t)(comp_len), (uint8_t)(comp_len >> 8),
            (uint8_t)(comp_len >> 16), (uint8_t)(comp_len >> 24),
            (uint8_t)(crc), (uint8_t)(crc >> 8),
            (uint8_t)(crc >> 16), (uint8_t)(crc >> 24)
        };
        fwrite(zheader, 1, sizeof(zheader), f);
        if (fwrite(compressed, 1, comp_len, f) != comp_len) {
            free(raw);
            free(compressed);
            fclose(f);
            remove(tmp_path);
            return 1;
        }
    }

    free(raw);
    free(compressed);
    if (fclose(f) != 0) {
        remove(tmp_path);
        return 1;
    }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    VerifyResult result;
    int rc = verify_path(tmp_path, &result);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp_path);

    if (rc != 0) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", error_string(result.error));
        return 1;
    }

    double seconds = (double)(t1.tv_sec - t0.tv_sec)
                   + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib_per_sec = ((double)n_sections * (double)chunk)
                       / (1024.0 * 1024.0);
    double rate = mib_per_sec / (seconds > 1e-9 ? seconds : 1e-9);

    printf("{\"ok\":true,\"types\":%u,\"funcs\":%u,\"exports\":%u,"
           "\"zdata_bytes\":%llu,\"digest\":\"%016llx\","
           "\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           result.types, result.funcs, result.exports,
           (unsigned long long)result.zdata_bytes,
           (unsigned long long)result.digest,
           seconds, rate);
    return 0;
}

int main(int argc, char **argv) {
    crc32_init();

    if (argc == 3 && strcmp(argv[1], "verify") == 0)
        return cmd_verify(argv[2]);
    if (argc == 2 && strcmp(argv[1], "bench") == 0)
        return run_bench();

    fprintf(stderr, "usage: wasmchk verify <module.wasm> | wasmchk bench\n");
    return 2;
}
