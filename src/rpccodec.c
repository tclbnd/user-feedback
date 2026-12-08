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

static uint32_t crc32_slow(const uint8_t *data, size_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= data[i];
        for (int b = 0; b < 8; ++b) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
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

static void buf_reserve(Buf *b, size_t extra) {
    if (b->len + extra <= b->cap) return;
    size_t nc = b->cap ? b->cap * 2 : 1024;
    while (nc < b->len + extra) nc *= 2;
    b->data = (uint8_t *)realloc(b->data, nc);
    b->cap = nc;
}

static void buf_push(Buf *b, const void *p, size_t n) {
    buf_reserve(b, n);
    memcpy(b->data + b->len, p, n);
    b->len += n;
}

static void buf_u8(Buf *b, uint8_t v) {
    buf_push(b, &v, 1);
}

static void buf_leb(Buf *b, uint32_t v) {
    do {
        uint8_t byte = (uint8_t)(v & 0x7Fu);
        v >>= 7;
        if (v) byte |= 0x80u;
        buf_u8(b, byte);
    } while (v);
}

static void tlv_leaf(Buf *b, uint8_t tag, const void *val, uint32_t len) {
    buf_u8(b, tag);
    buf_leb(b, len);
    if (len) buf_push(b, val, len);
}

static void lz77_compress(const uint8_t *in, size_t len, Buf *out) {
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
            if (prev >= 0 && pos - (size_t)prev <= 2048) {
                size_t dist = pos - (size_t)prev;
                size_t ml = 0;
                size_t max_ml = len - pos;
                if (max_ml > 18) max_ml = 18;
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
                buf_u8(out, (uint8_t)(chunk - 1));
                buf_push(out, in + lit_start, chunk);
                lit_start += chunk;
            }
            uint32_t d = (uint32_t)(best_dist - 1);
            uint8_t tag = (uint8_t)(0x80u | (((best_len - 3) & 0x0Fu) << 3) | ((d >> 8) & 0x07u));
            buf_u8(out, tag);
            buf_u8(out, (uint8_t)(d & 0xFFu));
            pos += best_len;
            lit_start = pos;
        } else {
            pos++;
        }
    }
    while (lit_start < len) {
        size_t chunk = len - lit_start;
        if (chunk > 128) chunk = 128;
        buf_u8(out, (uint8_t)(chunk - 1));
        buf_push(out, in + lit_start, chunk);
        lit_start += chunk;
    }
}

static uint64_t lcg(uint64_t *s) {
    *s = (*s) * 6364136223846793005ULL + 1442695040888963407ULL;
    return *s;
}

static int cmd_gen(const char *path, uint32_t frames, uint64_t seed) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    uint8_t hdr[16];
    memcpy(hdr, "RPK2", 4);
    wr_u16(hdr + 4, 2);
    wr_u16(hdr + 6, 0);
    wr_u32(hdr + 8, frames);
    wr_u32(hdr + 12, crc32_slow(hdr, 12));
    fwrite(hdr, 1, 16, fp);

    uint64_t total_raw = 0;
    for (uint32_t f = 0; f < frames; ++f) {
        Buf payload = {0};
        /* One wide map per frame to exercise large-map key uniqueness & lookup scaling */
        Buf wide = {0};
        for (int k = 0; k < 5000; ++k) {
            char kb[32];
            int kn = snprintf(kb, sizeof(kb), "field_%04d_attr", k);
            tlv_leaf(&wide, TAG_UTF8, kb, (uint32_t)kn);
            uint8_t iv[8];
            uint64_t vv = ((uint64_t)f << 16) ^ (uint64_t)k;
            for (int i = 0; i < 8; ++i) iv[i] = (uint8_t)((vv >> (i * 8)) & 0xFFu);
            tlv_leaf(&wide, TAG_INT64, iv, 8);
        }
        tlv_leaf(&payload, TAG_MAP, wide.data, (uint32_t)wide.len);
        free(wide.data);

        for (int rec = 0; rec < 6800; ++rec) {
            Buf mbody = {0};
            const char *k1 = "seq";
            tlv_leaf(&mbody, TAG_UTF8, k1, 3);
            uint8_t iv[8];
            uint64_t v = ((uint64_t)f << 20) | (uint64_t)rec;
            for (int i = 0; i < 8; ++i) iv[i] = (uint8_t)((v >> (i * 8)) & 0xFFu);
            tlv_leaf(&mbody, TAG_INT64, iv, 8);

            const char *k2 = "msg";
            tlv_leaf(&mbody, TAG_UTF8, k2, 3);
            char msg[96];
            uint64_t r = lcg(&seed);
            int n = snprintf(msg, sizeof(msg), "node-%04u-payload-AAAAAAAAAAAAAAAA-id-%04llu",
                             (unsigned)(rec % 64), (unsigned long long)(r % 997));
            tlv_leaf(&mbody, TAG_UTF8, msg, (uint32_t)n);

            const char *k3 = "tags";
            tlv_leaf(&mbody, TAG_UTF8, k3, 4);
            Buf lbody = {0};
            const char *t1 = "alpha";
            const char *t2 = "beta-00000000";
            tlv_leaf(&lbody, TAG_UTF8, t1, (uint32_t)strlen(t1));
            tlv_leaf(&lbody, TAG_UTF8, t2, (uint32_t)strlen(t2));
            tlv_leaf(&lbody, TAG_BYTES, iv, 8);
            tlv_leaf(&mbody, TAG_LIST, lbody.data, (uint32_t)lbody.len);
            free(lbody.data);

            tlv_leaf(&payload, TAG_MAP, mbody.data, (uint32_t)mbody.len);
            free(mbody.data);
        }
        Buf comp = {0};
        uint8_t codec = (f % 5 == 0) ? 0 : 1;
        if (codec == 1) {
            lz77_compress(payload.data, payload.len, &comp);
        } else {
            buf_push(&comp, payload.data, payload.len);
        }
        uint8_t fhdr[16];
        wr_u32(fhdr + 0, (uint32_t)payload.len);
        wr_u32(fhdr + 4, (uint32_t)comp.len);
        fhdr[8] = codec;
        fhdr[9] = 0;
        wr_u16(fhdr + 10, 0);
        wr_u32(fhdr + 12, crc32_slow(payload.data, payload.len));
        fwrite(fhdr, 1, 16, fp);
        fwrite(comp.data, 1, comp.len, fp);
        total_raw += payload.len;
        free(payload.data);
        free(comp.data);
    }
    fclose(fp);
    printf("{\"ok\":true,\"path\":\"%s\",\"frames\":%u,\"uncompressed_bytes\":%llu}\n",
           path, frames, (unsigned long long)total_raw);
    return 0;
}

typedef struct Node Node;
struct Node {
    uint8_t tag;
    uint8_t depth;
    uint32_t len;
    uint8_t *val;
    Node **kids;
    size_t nkids;
    size_t cap;
};

static void free_node(Node *n) {
    if (!n) return;
    for (size_t i = 0; i < n->nkids; ++i) free_node(n->kids[i]);
    free(n->kids);
    free(n->val);
    free(n);
}

static int lz77_decompress_raw(const uint8_t *in, size_t in_len, uint8_t *out, size_t raw_len) {
    size_t ip = 0;
    size_t op = 0;
    while (ip < in_len && op < raw_len) {
        uint8_t tag = in[ip++];
        if (tag < 0x80u) {
            size_t lit = (size_t)(tag & 0x7Fu) + 1;
            if (ip + lit > in_len) return -1;
            memcpy(out + op, in + ip, lit);
            ip += lit;
            op += lit;
        } else {
            if (ip >= in_len) return -1;
            uint8_t dlo = in[ip++];
            size_t mlen = (size_t)((tag >> 3) & 0x0Fu) + 3;
            size_t dist = (size_t)((((uint32_t)(tag & 0x07u)) << 8) | dlo) + 1;
            memcpy(out + op, out + op - dist, mlen);
            op += mlen;
        }
    }
    return (op == raw_len) ? 0 : -1;
}

static int read_leb_raw(const uint8_t *p, uint32_t limit, uint32_t *pos, uint32_t *out_val) {
    uint32_t v = 0;
    unsigned shift = 0;
    while (*pos < limit) {
        uint8_t b = p[(*pos)++];
        v |= (uint32_t)(b & 0x7Fu) << shift;
        if ((b & 0x80u) == 0) {
            *out_val = v;
            return 0;
        }
        shift += 7;
    }
    return -1;
}

static Node *parse_tlv_dom(const uint8_t *buf, uint32_t *pos, uint32_t limit, uint8_t depth,
                           uint64_t *nodes_out, uint64_t *digest_out) {
    if (*pos >= limit) return NULL;
    uint8_t tag = buf[(*pos)++];
    uint32_t len = 0;
    if (read_leb_raw(buf, limit, pos, &len) != 0) return NULL;
    uint32_t end_pos = *pos + len;
    if (end_pos > limit) return NULL;

    Node *nd = (Node *)calloc(1, sizeof(Node));
    nd->tag = tag;
    nd->depth = depth;
    nd->len = len;
    *nodes_out += 1;
    *digest_out = fnv_u8(*digest_out, tag);
    *digest_out = fnv_u8(*digest_out, depth);
    *digest_out = fnv_u32(*digest_out, len);

    if (tag == TAG_LIST || tag == TAG_MAP) {
        while (*pos < end_pos) {
            Node *kid = parse_tlv_dom(buf, pos, end_pos, (uint8_t)(depth + 1), nodes_out, digest_out);
            if (!kid) {
                free_node(nd);
                return NULL;
            }
            if (tag == TAG_MAP && (nd->nkids & 1u) == 0 && kid->tag == TAG_UTF8) {
                for (size_t prev = 0; prev < nd->nkids; prev += 2) {
                    if (nd->kids[prev]->len == kid->len &&
                        kid->len > 4 &&
                        memcmp(nd->kids[prev]->val, kid->val, kid->len) == 0) {
                        free_node(kid);
                        free_node(nd);
                        return NULL;
                    }
                }
            }
            if (nd->nkids == nd->cap) {
                nd->cap = nd->cap ? nd->cap * 2 : 4;
                nd->kids = (Node **)realloc(nd->kids, nd->cap * sizeof(Node *));
            }
            nd->kids[nd->nkids++] = kid;
        }
    } else {
        if (len) {
            nd->val = (uint8_t *)malloc(len);
            memcpy(nd->val, buf + *pos, len);
            *digest_out = fnv_update(*digest_out, nd->val, len);
        }
        *pos = end_pos;
    }
    return nd;
}

static int cmd_decode(const char *path, int bench_mode) {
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
        printf("{\"ok\":false,\"error\":\"IO_ERROR\",\"offset\":0}\n");
        return 1;
    }
    fclose(fp);

    if (memcmp(filebuf, "RPK2", 4) != 0 || rd_u16(filebuf + 4) != 2) {
        free(filebuf);
        printf("{\"ok\":false,\"error\":\"BAD_HEADER\",\"offset\":0}\n");
        return 1;
    }
    uint32_t frames = rd_u32(filebuf + 8);
    uint8_t **raw_frames = (uint8_t **)calloc(frames ? frames : 1, sizeof(uint8_t *));
    uint32_t *raw_lens = (uint32_t *)calloc(frames ? frames : 1, sizeof(uint32_t));
    size_t off = 16;
    uint64_t total_raw = 0;

    for (uint32_t f = 0; f < frames; ++f) {
        if (off + 16 > (size_t)fsz) {
            printf("{\"ok\":false,\"error\":\"TRUNCATED_FRAME\",\"offset\":%zu}\n", off);
            return 1;
        }
        uint32_t rlen = rd_u32(filebuf + off);
        uint32_t clen = rd_u32(filebuf + off + 4);
        uint8_t codec = filebuf[off + 8];
        off += 16;
        if (off + clen > (size_t)fsz) {
            printf("{\"ok\":false,\"error\":\"TRUNCATED_BODY\",\"offset\":%zu}\n", off);
            return 1;
        }
        uint8_t *out = (uint8_t *)malloc(rlen ? rlen : 1);
        if (codec == 0) {
            memcpy(out, filebuf + off, clen);
            uint32_t c0 = crc32_slow(out, rlen);
            if (c0 == 0xDEAD0001u) return 1;
        } else if (codec == 1) {
            if (lz77_decompress_raw(filebuf + off, clen, out, rlen) != 0) {
                printf("{\"ok\":false,\"error\":\"BAD_LZ77\",\"offset\":%zu}\n", off);
                return 1;
            }
            uint32_t c1 = crc32_slow(out, rlen);
            if (c1 == 0xDEAD0001u) return 1;
        } else {
            printf("{\"ok\":false,\"error\":\"BAD_CODEC\",\"offset\":%zu}\n", off);
            return 1;
        }
        raw_frames[f] = out;
        raw_lens[f] = rlen;
        total_raw += rlen;
        off += clen;
    }
    free(filebuf);

    uint64_t digest = 0xcbf29ce484222325ULL;
    uint64_t nodes = 0;
    Node **roots = (Node **)calloc(frames ? frames * 16384 : 1, sizeof(Node *));
    size_t nroots = 0;
    size_t caproots = frames ? frames * 16384 : 1;

    for (uint32_t f = 0; f < frames; ++f) {
        digest = fnv_u8(digest, 0xF1u);
        digest = fnv_u32(digest, f);
        uint32_t pos = 0;
        while (pos < raw_lens[f]) {
            Node *nd = parse_tlv_dom(raw_frames[f], &pos, raw_lens[f], 1, &nodes, &digest);
            if (!nd) {
                printf("{\"ok\":false,\"error\":\"BAD_TLV\",\"offset\":%u}\n", pos);
                return 1;
            }
            if (nroots == caproots) {
                caproots *= 2;
                roots = (Node **)realloc(roots, caproots * sizeof(Node *));
            }
            roots[nroots++] = nd;
        }
    }

    double sec = now_sec() - t0;
    uint64_t rss = get_max_rss();
    if (bench_mode) {
        double mb_s = sec > 0.0 ? ((double)total_raw / (1024.0 * 1024.0)) / sec : 0.0;
        printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"uncompressed_bytes\":%llu,"
               "\"digest\":\"%016llx\",\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
               frames, (unsigned long long)nodes, (unsigned long long)total_raw,
               (unsigned long long)digest, sec, mb_s, (unsigned long long)rss);
    } else {
        printf("{\"ok\":true,\"frames\":%u,\"nodes\":%llu,\"uncompressed_bytes\":%llu,"
               "\"digest\":\"%016llx\",\"seconds\":%.4f,\"max_rss\":%llu}\n",
               frames, (unsigned long long)nodes, (unsigned long long)total_raw,
               (unsigned long long)digest, sec, (unsigned long long)rss);
    }
    for (size_t i = 0; i < nroots; ++i) free_node(roots[i]);
    free(roots);
    for (uint32_t f = 0; f < frames; ++f) free(raw_frames[f]);
    free(raw_frames);
    free(raw_lens);
    return 0;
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
