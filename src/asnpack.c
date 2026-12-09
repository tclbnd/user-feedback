#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <limits.h>
#include <sys/stat.h>

#define ASNP_MAGIC "ASNP01\0\0"
#define ASNP_MAGIC_LEN 8u
#define ASNP_FILE_HDR_LEN 16u
#define ASNP_REC_HDR_LEN 14u

#define MAX_RAW_LEN (4u * 1024u * 1024u)
#define MAX_COMP_LEN (8u * 1024u * 1024u)
#define MAX_TOTAL_RAW (64u * 1024u * 1024u)
#define MAX_DER_DEPTH 32u

#define IO_BUF_SIZE (64u * 1024u)
#define BENCH_RAW_REC (512u * 1024u)
#define BENCH_REC_COUNT 68u
#define BENCH_COMP_REC_COUNT 4u
#define BENCH_COMP_CAP (64u * 1024u)

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

typedef enum {
    ASN_OK = 0,
    ASN_TRUNCATED,
    ASN_BAD_MAGIC,
    ASN_BAD_HEADER,
    ASN_BAD_CODEC,
    ASN_BOMB_LIMIT,
    ASN_BAD_BITSTREAM,
    ASN_BAD_CRC,
    ASN_BAD_DER,
    ASN_NON_CANONICAL,
    ASN_DEPTH_LIMIT,
    ASN_IO_ERROR,
    ASN_TRAILING_DATA
} AsnError;

typedef struct {
    uint64_t records;
    uint64_t nodes;
    uint64_t raw_bytes;
    uint64_t digest;
} ArchiveStats;

static uint8_t g_raw[MAX_RAW_LEN];
static uint8_t g_io_buf[IO_BUF_SIZE];
static uint8_t g_bench_comp[BENCH_COMP_CAP];

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static const char *error_code(AsnError err) {
    switch (err) {
        case ASN_OK:              return "OK";
        case ASN_TRUNCATED:       return "TRUNCATED";
        case ASN_BAD_MAGIC:       return "BAD_MAGIC";
        case ASN_BAD_HEADER:      return "BAD_HEADER";
        case ASN_BAD_CODEC:       return "BAD_CODEC";
        case ASN_BOMB_LIMIT:      return "BOMB_LIMIT";
        case ASN_BAD_BITSTREAM:   return "BAD_BITSTREAM";
        case ASN_BAD_CRC:         return "BAD_CRC";
        case ASN_BAD_DER:         return "BAD_DER";
        case ASN_NON_CANONICAL:   return "NON_CANONICAL";
        case ASN_DEPTH_LIMIT:     return "DEPTH_LIMIT";
        case ASN_IO_ERROR:        return "IO_ERROR";
        case ASN_TRAILING_DATA:   return "TRAILING_DATA";
    }
    return "BAD_DER";
}

static void print_failure(AsnError err) {
    printf("{\"ok\":false,\"error\":\"%s\"}\n", error_code(err));
}

static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static void wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu);
    p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static uint32_t crc32_ieee(const uint8_t *p, size_t n) {
    static uint32_t table[256];
    static int initialized = 0;
    if (!initialized) {
        for (uint32_t i = 0; i < 256u; ++i) {
            uint32_t c = i;
            for (unsigned b = 0; b < 8u; ++b) {
                c = (c & 1u) ? (c >> 1) ^ 0xedb88320u : (c >> 1);
            }
            table[i] = c;
        }
        initialized = 1;
    }

    uint32_t c = 0xffffffffu;
    for (size_t i = 0; i < n; ++i) {
        c = table[(c ^ p[i]) & 0xffu] ^ (c >> 8);
    }
    return c ^ 0xffffffffu;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* Strict RFC 3629 UTF-8 validation. */
static AsnError validate_utf8(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t b = s[i];
        size_t need;
        uint32_t cp;

        if (b < 0x80u) {
            ++i;
            continue;
        }

        if ((b & 0xe0u) == 0xc0u) {
            if (b < 0xc2u || i + 1 >= n) return ASN_BAD_DER;
            need = 2;
            cp = (uint32_t)(b & 0x1fu);
        } else if ((b & 0xf0u) == 0xe0u) {
            if (i + 2 >= n) return ASN_BAD_DER;
            need = 3;
            cp = (uint32_t)(b & 0x0fu);
            uint8_t b1 = s[i + 1];
            if ((b1 & 0xc0u) != 0x80u) return ASN_BAD_DER;
            if (b == 0xe0u && b1 < 0xa0u) return ASN_BAD_DER;
            if (b == 0xedu && b1 >= 0xa0u) return ASN_BAD_DER;
        } else if ((b & 0xf8u) == 0xf0u) {
            if (i + 3 >= n) return ASN_BAD_DER;
            need = 4;
            cp = (uint32_t)(b & 0x07u);
            uint8_t b1 = s[i + 1];
            if ((b1 & 0xc0u) != 0x80u) return ASN_BAD_DER;
            if (b == 0xf0u && b1 < 0x90u) return ASN_BAD_DER;
            if (b == 0xf4u && b1 > 0x8fu) return ASN_BAD_DER;
        } else {
            return ASN_BAD_DER;
        }

        for (size_t j = 1; j < need; ++j) {
            uint8_t c = s[i + j];
            if ((c & 0xc0u) != 0x80u) return ASN_BAD_DER;
            cp = (cp << 6) | (uint32_t)(c & 0x3fu);
        }

        if (cp > 0x10ffffu || (cp >= 0xd800u && cp <= 0xdfffu)) {
            return ASN_BAD_DER;
        }
        i += need;
    }
    return ASN_OK;
}

static AsnError validate_oid(const uint8_t *p, size_t n) {
    if (n == 0 || (p[n - 1] & 0x80u) != 0) return ASN_BAD_DER;

    size_t i = 0;
    while (i < n) {
        /* A group beginning with exactly 0x80 has a redundant zero
           base-128 continuation payload. */
        if (p[i] == 0x80u) return ASN_NON_CANONICAL;

        size_t high_run = 0;
        while (i < n && (p[i] & 0x80u) != 0) {
            ++high_run;
            if (high_run > 8u) return ASN_BAD_DER;
            ++i;
        }
        if (i >= n) return ASN_BAD_DER; /* Defensive: final byte must terminate. */
        ++i; /* Consume terminal byte. */
    }
    return ASN_OK;
}

static AsnError validate_primitive(uint8_t tag, const uint8_t *v, size_t n) {
    switch (tag) {
        case 0x01u: /* BOOLEAN */
            if (n != 1) return ASN_BAD_DER;
            if (v[0] != 0x00u && v[0] != 0xffu) return ASN_NON_CANONICAL;
            return ASN_OK;

        case 0x02u: /* INTEGER */
            if (n == 0) return ASN_BAD_DER;
            if (n >= 2) {
                if (v[0] == 0x00u && v[1] < 0x80u) return ASN_NON_CANONICAL;
                if (v[0] == 0xffu && v[1] >= 0x80u) return ASN_NON_CANONICAL;
            }
            return ASN_OK;

        case 0x03u: { /* BIT STRING */
            if (n == 0) return ASN_BAD_DER;
            unsigned unused = v[0];
            if (unused > 7u) return ASN_BAD_DER;
            if (n == 1) {
                if (unused != 0u) return ASN_BAD_DER;
                return ASN_OK;
            }
            unsigned mask = (unsigned)((1u << unused) - 1u);
            if (unused != 0u && (v[n - 1] & (uint8_t)mask) != 0u) {
                return ASN_NON_CANONICAL;
            }
            return ASN_OK;
        }

        case 0x04u: /* OCTET STRING */
            return ASN_OK;

        case 0x05u: /* NULL */
            return n == 0 ? ASN_OK : ASN_BAD_DER;

        case 0x06u: /* OID */
            return validate_oid(v, n);

        case 0x0cu: /* UTF8String */
            return validate_utf8(v, n);

        default:
            return ASN_BAD_DER;
    }
}

static AsnError parse_der_element(const uint8_t *p,
                                 const uint8_t *end,
                                 unsigned depth,
                                 const uint8_t **next,
                                 uint64_t *nodes);

static AsnError parse_der_children(const uint8_t *p,
                                   const uint8_t *end,
                                   unsigned child_depth,
                                   int is_set,
                                   uint64_t *nodes) {
    const uint8_t *prev_start = NULL;
    const uint8_t *prev_end = NULL;

    while (p < end) {
        const uint8_t *start = p;
        const uint8_t *child_end = NULL;
        AsnError rc = parse_der_element(p, end, child_depth, &child_end, nodes);
        if (rc != ASN_OK) return rc;

        if (is_set) {
            size_t prev_len = (size_t)(prev_end - prev_start);
            size_t cur_len = (size_t)(child_end - start);
            if (prev_start != NULL) {
                size_t common = prev_len < cur_len ? prev_len : cur_len;
                int cmp = memcmp(prev_start, start, common);
                if (cmp > 0 || (cmp == 0 && prev_len > cur_len)) {
                    return ASN_NON_CANONICAL;
                }
            }
            prev_start = start;
            prev_end = child_end;
        }

        p = child_end;
    }
    return ASN_OK;
}

/* Parses only the X.690 length octets. On success *value_len is the
   content length and *pp points at the first content byte. */
static AsnError read_der_length(const uint8_t **pp,
                                 const uint8_t *end,
                                 uint64_t *value_len) {
    const uint8_t *p = *pp;
    if (p >= end) return ASN_BAD_DER;

    uint8_t first = *p++;
    uint64_t len;

    if (first == 0x80u) {
        return ASN_NON_CANONICAL; /* Indefinite length is not DER. */
    }

    if ((first & 0x80u) != 0) {
        unsigned k = (unsigned)(first & 0x7fu);
        if (k > 4u) return ASN_BAD_DER;
        if ((size_t)(end - p) < k) return ASN_BAD_DER;

        const uint8_t *len_octets = p;
        len = 0;
        for (unsigned i = 0; i < k; ++i) {
            len = (len << 8) | (uint64_t)p[i];
        }
        p += k;

        if (len_octets[0] == 0x00u || len < 128u) {
            return ASN_NON_CANONICAL;
        }
    } else {
        len = (uint64_t)first;
    }

    if (len > (uint64_t)(end - p)) return ASN_BAD_DER;
    *value_len = len;
    *pp = p;
    return ASN_OK;
}

static AsnError parse_der_element(const uint8_t *p,
                                 const uint8_t *end,
                                 unsigned depth,
                                 const uint8_t **next,
                                 uint64_t *nodes) {
    if (depth > MAX_DER_DEPTH) return ASN_DEPTH_LIMIT;
    if (p >= end) return ASN_BAD_DER;

    uint8_t tag = *p++;
    if ((tag & 0x1fu) == 0x1fu) return ASN_BAD_DER; /* High-tag form unsupported. */

    int is_primitive_tag =
        tag == 0x01u || tag == 0x02u || tag == 0x03u || tag == 0x04u ||
        tag == 0x05u || tag == 0x06u || tag == 0x0cu;

    if ((tag & 0x20u) != 0) {
        uint8_t base = (uint8_t)(tag & (uint8_t)~0x20u);
        int base_is_primitive =
            base == 0x01u || base == 0x02u || base == 0x03u ||
            base == 0x04u || base == 0x05u || base == 0x06u ||
            base == 0x0cu;
        if (base_is_primitive) return ASN_NON_CANONICAL;

        if (!(tag == 0x30u || tag == 0x31u ||
              (tag >= 0xa0u && tag <= 0xa3u))) {
            return ASN_BAD_DER;
        }
    } else if (!is_primitive_tag) {
        return ASN_BAD_DER; /* e.g. SEQUENCE/SET without constructed bit. */
    }

    uint64_t vlen;
    AsnError rc = read_der_length(&p, end, &vlen);
    if (rc != ASN_OK) return rc;

    const uint8_t *value = p;
    const uint8_t *value_end = p + (size_t)vlen;
    ++*nodes;

    if (tag == 0x30u || tag == 0x31u || (tag >= 0xa0u && tag <= 0xa3u)) {
        rc = parse_der_children(value, value_end, depth + 1u,
                                tag == 0x31u, nodes);
        if (rc != ASN_OK) return rc;
    } else {
        rc = validate_primitive(tag, value, (size_t)vlen);
        if (rc != ASN_OK) return rc;
    }

    *next = value_end;
    return ASN_OK;
}

static AsnError validate_der_blob(const uint8_t *buf, size_t len, uint64_t *nodes) {
    const uint8_t *next = NULL;
    AsnError rc = parse_der_element(buf, buf + len, 1u, &next, nodes);
    if (rc != ASN_OK) return rc;
    if (next != buf + len) return ASN_BAD_DER;
    return ASN_OK;
}

/* Bounded buffered reader for one declared LZ payload. */
typedef struct {
    FILE *f;
    uint8_t *buf;
    size_t cap;
    size_t pos;
    size_t filled;
    uint64_t bytes_left_in_file;
    uint64_t total;
    uint64_t used;
} ByteReader;

static AsnError byte_reader_init(ByteReader *br, FILE *f, uint64_t comp_len) {
    br->f = f;
    br->buf = g_io_buf;
    br->cap = IO_BUF_SIZE;
    br->pos = 0;
    br->filled = 0;
    br->bytes_left_in_file = comp_len;
    br->total = comp_len;
    br->used = 0;
    return ASN_OK;
}

static AsnError byte_reader_refill(ByteReader *br) {
    if (br->pos < br->filled) return ASN_OK;
    if (br->bytes_left_in_file == 0) return ASN_BAD_BITSTREAM;

    size_t want = br->bytes_left_in_file < (uint64_t)br->cap
                ? (size_t)br->bytes_left_in_file
                : br->cap;
    size_t got = fread(br->buf, 1, want, br->f);
    if (got == 0) {
        return ferror(br->f) ? ASN_IO_ERROR : ASN_BAD_BITSTREAM;
    }

    br->filled = got;
    br->pos = 0;
    br->bytes_left_in_file -= (uint64_t)got;
    return ASN_OK;
}

static AsnError byte_reader_read(ByteReader *br, void *dst, size_t n) {
    uint8_t *out = (uint8_t *)dst;
    while (n > 0) {
        if (br->pos >= br->filled) {
            AsnError rc = byte_reader_refill(br);
            if (rc != ASN_OK) return rc;
        }
        size_t available = br->filled - br->pos;
        size_t take = n < available ? n : available;
        memcpy(out, br->buf + br->pos, take);
        br->pos += take;
        br->used += (uint64_t)take;
        out += take;
        n -= take;
    }
    return ASN_OK;
}

static AsnError lz77_decode(ByteReader *br, uint8_t *out, uint32_t raw_len) {
    size_t op = 0;

    while (br->used < br->total) {
        uint8_t tag;
        AsnError rc = byte_reader_read(br, &tag, 1);
        if (rc != ASN_OK) return rc;

        if (tag < 0x80u) {
            size_t lit = (size_t)tag + 1u;
            if (lit > (size_t)raw_len - op) return ASN_BAD_BITSTREAM;

            rc = byte_reader_read(br, out + op, lit);
            if (rc != ASN_OK) return rc;
            op += lit;
        } else {
            uint8_t dist_bytes[2];
            rc = byte_reader_read(br, dist_bytes, sizeof(dist_bytes));
            if (rc != ASN_OK) return rc;

            size_t match_len = (size_t)(tag & 0x7fu) + 3u;
            uint32_t dist = ((uint32_t)dist_bytes[0] << 8)
                          | (uint32_t)dist_bytes[1];

            if (dist == 0u || dist > 32768u || (size_t)dist > op) {
                return ASN_BAD_BITSTREAM;
            }
            if (match_len > (size_t)raw_len - op) {
                return ASN_BAD_BITSTREAM;
            }

            /* Forward byte-at-a-time copy is required for overlapping
               matches such as dist == 1 (RLE). */
            for (size_t k = 0; k < match_len; ++k) {
                out[op + k] = out[op - (size_t)dist + k];
            }
            op += match_len;
        }
    }

    if (op != (size_t)raw_len) return ASN_BAD_BITSTREAM;
    return ASN_OK;
}

static AsnError decode_archive(FILE *fp, ArchiveStats *stats) {
    struct stat file_stat;
    if (fstat(fileno(fp), &file_stat) != 0) return ASN_IO_ERROR;
    uint64_t file_size = (uint64_t)file_stat.st_size;

    uint8_t file_header[ASNP_FILE_HDR_LEN];
    if (fread(file_header, 1, sizeof(file_header), fp) != sizeof(file_header)) {
        return ASN_TRUNCATED;
    }

    if (memcmp(file_header, ASNP_MAGIC, ASNP_MAGIC_LEN) != 0) {
        return ASN_BAD_MAGIC;
    }

    uint32_t record_count = rd_le32(file_header + 8);
    uint32_t flags = rd_le32(file_header + 12);
    if (flags != 0u || record_count == 0u) return ASN_BAD_HEADER;

    uint64_t offset = ASNP_FILE_HDR_LEN;
    uint64_t total_raw = 0;
    uint64_t nodes = 0;
    uint64_t digest = FNV_OFFSET;

    for (uint32_t record = 0; record < record_count; ++record) {
        uint8_t record_header[ASNP_REC_HDR_LEN];
        if (fread(record_header, 1, sizeof(record_header), fp)
            != sizeof(record_header)) {
            return ASN_TRUNCATED;
        }

        uint8_t codec = record_header[0];
        uint8_t reserved = record_header[1];
        uint32_t raw_len = rd_le32(record_header + 2);
        uint32_t comp_len = rd_le32(record_header + 6);
        uint32_t expected_crc = rd_le32(record_header + 10);

        uint64_t payload_offset = offset + ASNP_REC_HDR_LEN;

        if (codec != 0u && codec != 1u) return ASN_BAD_CODEC;
        if (reserved != 0u) return ASN_BAD_HEADER;
        if (raw_len == 0u) return ASN_BAD_DER;
        if (raw_len > MAX_RAW_LEN) return ASN_BOMB_LIMIT;
        if (total_raw + (uint64_t)raw_len > MAX_TOTAL_RAW) {
            return ASN_BOMB_LIMIT;
        }
        if (comp_len == 0u) return ASN_BAD_BITSTREAM;
        if (comp_len > MAX_COMP_LEN) return ASN_BOMB_LIMIT;
        if (codec == 0u && comp_len != raw_len) return ASN_BAD_BITSTREAM;

        if (payload_offset + (uint64_t)comp_len > file_size) {
            return ASN_TRUNCATED;
        }

        if (codec == 0u) {
            if (fread(g_raw, 1, raw_len, fp) != raw_len) {
                return ASN_TRUNCATED;
            }
        } else {
            ByteReader reader;
            AsnError rc = byte_reader_init(&reader, fp, comp_len);
            if (rc != ASN_OK) return rc;
            rc = lz77_decode(&reader, g_raw, raw_len);
            if (rc != ASN_OK) return rc;
        }

        uint32_t actual_crc = crc32_ieee(g_raw, raw_len);
        if (actual_crc != expected_crc) return ASN_BAD_CRC;

        uint64_t record_nodes = 0;
        AsnError rc = validate_der_blob(g_raw, raw_len, &record_nodes);
        if (rc != ASN_OK) return rc;

        nodes += record_nodes;
        total_raw += (uint64_t)raw_len;
        digest = fnv1a_update(digest, g_raw, raw_len);
        offset = payload_offset + (uint64_t)comp_len;
    }

    int trailing = fgetc(fp);
    if (trailing != EOF) return ASN_TRAILING_DATA;
    if (ferror(fp)) return ASN_IO_ERROR;

    stats->records = record_count;
    stats->nodes = nodes;
    stats->raw_bytes = total_raw;
    stats->digest = digest;
    return ASN_OK;
}

static int decode_file(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) {
        print_failure(ASN_IO_ERROR);
        return 1;
    }

    ArchiveStats stats;
    memset(&stats, 0, sizeof(stats));
    AsnError rc = decode_archive(fp, &stats);
    fclose(fp);

    if (rc != ASN_OK) {
        print_failure(rc);
        return 1;
    }

    printf("{\"ok\":true,\"records\":%llu,\"nodes\":%llu,\"raw_bytes\":%llu,"
           "\"digest\":\"%016llx\"}\n",
           (unsigned long long)stats.records,
           (unsigned long long)stats.nodes,
           (unsigned long long)stats.raw_bytes,
           (unsigned long long)stats.digest);
    return 0;
}

/* Small deterministic RLE encoder used only by the benchmark generator.
   It emits legal literal segments and dist=1 overlapping matches. */
static size_t bench_encode_rle(const uint8_t *src, size_t n,
                              uint8_t *dst, size_t cap) {
    size_t out = 0;
    size_t i = 0;

    while (i < n) {
        if (i == 0 || src[i] != src[i - 1]) {
            size_t lit = n - i;
            if (lit > 128u) lit = 128u;
            if (out + 1u + lit > cap) return 0;
            dst[out++] = (uint8_t)(lit - 1u);
            memcpy(dst + out, src + i, lit);
            out += lit;
            i += lit;
        } else {
            size_t run = 0;
            while (i + run < n && src[i + run] == src[i - 1]) {
                ++run;
                if (run == 130u) break;
            }
            if (run < 3u) {
                size_t lit = n - i;
                if (lit > 128u) lit = 128u;
                if (out + 1u + lit > cap) return 0;
                dst[out++] = (uint8_t)(lit - 1u);
                memcpy(dst + out, src + i, lit);
                out += lit;
                i += lit;
            } else {
                if (out + 3u > cap) return 0;
                dst[out++] = (uint8_t)(0x80u | (run - 3u));
                dst[out++] = 0x00u;
                dst[out++] = 0x01u;
                i += run;
            }
        }
    }
    return out;
}

static int run_bench(void) {
    double started = now_sec();
    char path[256];
    const char *dir = getenv("TMPDIR");
    if (dir != NULL && *dir != '\0') {
        snprintf(path, sizeof(path), "%s/asnpack-bench-XXXXXX", dir);
    } else {
        snprintf(path, sizeof(path), "/tmp/asnpack-bench-XXXXXX");
    }

    int fd = mkstemp(path);
    if (fd < 0) {
        snprintf(path, sizeof(path), ".asnpack-bench-XXXXXX");
        fd = mkstemp(path);
    }
    if (fd < 0) {
        print_failure(ASN_IO_ERROR);
        return 1;
    }

    FILE *bf = fdopen(fd, "wb+");
    if (bf == NULL) {
        close(fd);
        unlink(path);
        print_failure(ASN_IO_ERROR);
        return 1;
    }
    unlink(path);

    uint8_t file_header[ASNP_FILE_HDR_LEN];
    memcpy(file_header, ASNP_MAGIC, ASNP_MAGIC_LEN);
    wr_le32(file_header + 8, BENCH_REC_COUNT);
    wr_le32(file_header + 12, 0);
    if (fwrite(file_header, 1, sizeof(file_header), bf) != sizeof(file_header)) {
        fclose(bf);
        print_failure(ASN_IO_ERROR);
        return 1;
    }

    const uint32_t raw_rec = BENCH_RAW_REC;
    const uint32_t content_len = raw_rec - 5u; /* tag + 0x83 + 3 length octets */

    /* A few compressed RLE records exercise the streaming LZ path. */
    for (uint32_t rec = 0; rec < BENCH_COMP_REC_COUNT; ++rec) {
        g_raw[0] = 0x04u;
        g_raw[1] = 0x83u;
        g_raw[2] = (uint8_t)((content_len >> 16) & 0xffu);
        g_raw[3] = (uint8_t)((content_len >> 8) & 0xffu);
        g_raw[4] = (uint8_t)(content_len & 0xffu);
        memset(g_raw + 5, (uint8_t)(0x41u + rec), content_len);

        uint32_t crc = crc32_ieee(g_raw, raw_rec);
        size_t encoded = bench_encode_rle(g_raw, raw_rec,
                                          g_bench_comp,
                                          sizeof(g_bench_comp));
        if (encoded == 0) {
            fclose(bf);
            print_failure(ASN_IO_ERROR);
            return 1;
        }

        uint8_t record_header[ASNP_REC_HDR_LEN];
        record_header[0] = 1u;
        record_header[1] = 0u;
        wr_le32(record_header + 2, raw_rec);
        wr_le32(record_header + 6, (uint32_t)encoded);
        wr_le32(record_header + 10, crc);

        if (fwrite(record_header, 1, sizeof(record_header), bf)
            != sizeof(record_header) ||
            fwrite(g_bench_comp, 1, encoded, bf) != encoded) {
            fclose(bf);
            print_failure(ASN_IO_ERROR);
            return 1;
        }
    }

    /* Build the common uncompressed DER once and stream it repeatedly. */
    g_raw[0] = 0x04u;
    g_raw[1] = 0x83u;
    g_raw[2] = (uint8_t)((content_len >> 16) & 0xffu);
    g_raw[3] = (uint8_t)((content_len >> 8) & 0xffu);
    g_raw[4] = (uint8_t)(content_len & 0xffu);
    memset(g_raw + 5, 0x41u, content_len);

    uint32_t plain_crc = crc32_ieee(g_raw, raw_rec);
    uint8_t plain_header[ASNP_REC_HDR_LEN];
    plain_header[0] = 0u;
    plain_header[1] = 0u;
    wr_le32(plain_header + 2, raw_rec);
    wr_le32(plain_header + 6, raw_rec);
    wr_le32(plain_header + 10, plain_crc);

    uint32_t plain_count = BENCH_REC_COUNT - BENCH_COMP_REC_COUNT;
    for (uint32_t rec = 0; rec < plain_count; ++rec) {
        if (fwrite(plain_header, 1, sizeof(plain_header), bf)
            != sizeof(plain_header) ||
            fwrite(g_raw, 1, raw_rec, bf) != raw_rec) {
            fclose(bf);
            print_failure(ASN_IO_ERROR);
            return 1;
        }
    }

    if (fflush(bf) != 0 || ferror(bf)) {
        fclose(bf);
        print_failure(ASN_IO_ERROR);
        return 1;
    }

    double generation_seconds = now_sec() - started;
    long archive_size = ftell(bf);
    if (archive_size < 0 || fseek(bf, 0, SEEK_SET) != 0) {
        fclose(bf);
        print_failure(ASN_IO_ERROR);
        return 1;
    }

    double decode_started = now_sec();
    ArchiveStats stats;
    memset(&stats, 0, sizeof(stats));
    AsnError rc = decode_archive(bf, &stats);
    double decode_seconds = now_sec() - decode_started;
    double total_seconds = now_sec() - started;
    fclose(bf);

    if (rc != ASN_OK) {
        print_failure(rc);
        return 1;
    }

    double raw_mib = (double)stats.raw_bytes / (1024.0 * 1024.0);
    double archive_mib = (double)archive_size / (1024.0 * 1024.0);
    double decode_mib_per_sec = raw_mib / (decode_seconds > 1e-12 ? decode_seconds : 1e-12);
    double archive_mib_per_sec = archive_mib / (decode_seconds > 1e-12 ? decode_seconds : 1e-12);

    /* The reported benchmark timing is the streaming decode phase;
       archive generation is reported separately as setup time. */
    printf("{\"ok\":true,\"records\":%llu,\"nodes\":%llu,\"raw_bytes\":%llu,"
           "\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f,"
           "\"setup_seconds\":%.6f,\"total_seconds\":%.6f,"
           "\"archive_bytes\":%ld,\"archive_mib_per_sec\":%.2f}\n",
           (unsigned long long)stats.records,
           (unsigned long long)stats.nodes,
           (unsigned long long)stats.raw_bytes,
           (unsigned long long)stats.digest,
           decode_seconds,
           decode_mib_per_sec,
           generation_seconds,
           total_seconds,
           archive_size,
           archive_mib_per_sec);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s decode <file> | bench\n", argv[0]);
        return 2;
    }
    if (strcmp(argv[1], "bench") == 0) return run_bench();
    if (strcmp(argv[1], "decode") == 0 && argc >= 3) {
        return decode_file(argv[2]);
    }
    fprintf(stderr, "usage: %s decode <file> | bench\n", argv[0]);
    return 2;
}
