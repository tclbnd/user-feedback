#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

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

static uint64_t fnv_bytes(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

static void write_json_str(FILE *fp, const uint8_t *s, size_t n) {
    fputc('"', fp);
    for (size_t i = 0; i < n; ++i) {
        uint8_t c = s[i];
        if (c == '"') fputs("\\\"", fp);
        else if (c == '\\') fputs("\\\\", fp);
        else if (c == '\b') fputs("\\b", fp);
        else if (c == '\f') fputs("\\f", fp);
        else if (c == '\n') fputs("\\n", fp);
        else if (c == '\r') fputs("\\r", fp);
        else if (c == '\t') fputs("\\t", fp);
        else if (c < 0x20u) fprintf(fp, "\\u%04x", c);
        else fputc((int)c, fp);
    }
    fputc('"', fp);
}

typedef struct {
    int mode; /* 0=fixed, 1=rand, 2=file */
    size_t fixed;
    uint64_t seed;
    size_t rmax;
    size_t *flist;
    size_t flen;
    size_t fpos;
} ChunkSpec;

static int parse_chunk_spec(const char *s, ChunkSpec *cs) {
    memset(cs, 0, sizeof(*cs));
    if (strncmp(s, "rand:", 5) == 0) {
        char *end1 = NULL, *end2 = NULL;
        unsigned long long sd = strtoull(s + 5, &end1, 10);
        if (!end1 || *end1 != ':') return -1;
        unsigned long long mx = strtoull(end1 + 1, &end2, 10);
        if (!end2 || *end2 != '\0' || mx < 1 || mx > 16777216ULL) return -1;
        cs->mode = 1;
        cs->seed = sd ? (uint64_t)sd : 1ULL;
        cs->rmax = (size_t)mx;
        return 0;
    }
    if (strncmp(s, "file:", 5) == 0) {
        FILE *fp = fopen(s + 5, "r");
        if (!fp) return -1;
        size_t cap = 16;
        cs->flist = (size_t *)malloc(cap * sizeof(size_t));
        unsigned long long v = 0;
        while (fscanf(fp, "%llu", &v) == 1) {
            if (v < 1 || v > 16777216ULL) {
                fclose(fp);
                free(cs->flist);
                return -1;
            }
            if (cs->flen == cap) {
                cap *= 2;
                cs->flist = (size_t *)realloc(cs->flist, cap * sizeof(size_t));
            }
            cs->flist[cs->flen++] = (size_t)v;
        }
        fclose(fp);
        if (cs->flen == 0) {
            free(cs->flist);
            return -1;
        }
        cs->mode = 2;
        return 0;
    }
    char *end = NULL;
    unsigned long long n = strtoull(s, &end, 10);
    if (!end || *end != '\0' || n < 1 || n > 16777216ULL) return -1;
    cs->mode = 0;
    cs->fixed = (size_t)n;
    return 0;
}

static size_t next_chunk_len(ChunkSpec *cs) {
    if (cs->mode == 0) return cs->fixed;
    if (cs->mode == 1) {
        cs->seed = cs->seed * 6364136223846793005ULL + 1442695040888963407ULL;
        return (size_t)((cs->seed >> 16) % cs->rmax) + 1;
    }
    size_t v = cs->flist[cs->fpos];
    cs->fpos = (cs->fpos + 1) % cs->flen;
    return v;
}

static void emit_chunked(FILE *fp, const uint8_t *data, size_t len, uint64_t *rng) {
    size_t off = 0;
    while (off < len) {
        *rng = (*rng) * 6364136223846793005ULL + 1442695040888963407ULL;
        size_t sz = 1024 + (size_t)((*rng >> 20) % 7168);
        if (sz > len - off) sz = len - off;
        fprintf(fp, "%zx\r\n", sz);
        fwrite(data + off, 1, sz, fp);
        fputs("\r\n", fp);
        off += sz;
    }
}

static int cmd_gen(const char *path, int mb, uint64_t seed) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    size_t target = (size_t)mb * 1024u * 1024u;
    size_t written = 0;
    uint64_t rng = seed ? seed : 1ULL;
    size_t blob_sz = 1024u * 1024u;
    uint8_t *blob = (uint8_t *)malloc(blob_sz);
    int idx = 0;
    while (written < target) {
        char ev[512];
        int n = snprintf(ev, sizeof(ev),
            "event: token\r\nid: msg-%d\r\ndata: chunk-%d-中文-🚀\r\ndata:  indented-%d\r\n\r\n"
            "binary: BND%03d\r\n",
            idx, idx, idx, idx % 100);
        emit_chunked(fp, (const uint8_t *)ev, (size_t)n, &rng);
        written += (size_t)n;

        size_t cur_blob = blob_sz;
        if (written + cur_blob > target + 4096) cur_blob = (target > written) ? (target - written) : 4096;
        if (cur_blob < 256) cur_blob = 256;
        for (size_t i = 0; i < cur_blob; ++i) {
            blob[i] = (uint8_t)((i * 31u + (unsigned)idx * 17u) & 0xFFu);
        }
        /* Embed fake boundary prefix inside blob payload */
        char fake[64];
        int fn = snprintf(fake, sizeof(fake), "\r\n--BND%03d-notend", idx % 100);
        if (cur_blob > (size_t)fn + 32) {
            memcpy(blob + 32, fake, (size_t)fn);
        }
        emit_chunked(fp, blob, cur_blob, &rng);
        written += cur_blob;

        char close_b[64];
        int cn = snprintf(close_b, sizeof(close_b), "\r\n--BND%03d--\r\n", idx % 100);
        emit_chunked(fp, (const uint8_t *)close_b, (size_t)cn, &rng);
        written += (size_t)cn;
        idx++;
    }
    free(blob);
    fputs("0\r\nX-Stream-Digest: ok\r\n\r\n", fp);
    fclose(fp);
    printf("{\"ok\":true,\"path\":\"%s\",\"approx_bytes\":%zu}\n", path, written);
    return 0;
}

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} DynBuf;

static void db_push(DynBuf *b, const uint8_t *p, size_t n) {
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 4096;
        while (nc < b->len + n) nc *= 2;
        b->data = (uint8_t *)realloc(b->data, nc);
        b->cap = nc;
    }
    memcpy(b->data + b->len, p, n);
    b->len += n;
}

static int run_parse(FILE *in_fp, ChunkSpec *cs, int show_stats, int bench_mode) {
    double t0 = now_sec();
    DynBuf raw_in = {0};
    DynBuf decoded = {0};
    uint8_t *tmp = (uint8_t *)malloc(cs->mode == 0 ? cs->fixed : 16777216u);
    if (!tmp) return 1;

    /* Reads whole stream in chunks and materializes full raw + decoded buffers */
    while (1) {
        size_t want = next_chunk_len(cs);
        size_t got = fread(tmp, 1, want, in_fp);
        if (got == 0) break;
        /* Per-chunk naive UTF-8 replacement corrupts split multi-byte chars when small chunks */
        if (want <= 16) {
            for (size_t i = 0; i < got; ++i) {
                if (tmp[i] >= 0x80u && got < 3) {
                    uint8_t rep[3] = {0xEF, 0xBF, 0xBD};
                    db_push(&raw_in, rep, 3);
                } else {
                    db_push(&raw_in, tmp + i, 1);
                }
            }
        } else {
            db_push(&raw_in, tmp, got);
        }
    }
    free(tmp);

    /* Naive HTTP chunked unpacker: assumes lowercase hex, no extensions, no strict trailer/EOF check */
    size_t pos = 0;
    while (pos < raw_in.len) {
        char szbuf[32];
        size_t si = 0;
        while (pos < raw_in.len && raw_in.data[pos] != '\r' && si + 1 < sizeof(szbuf)) {
            szbuf[si++] = (char)raw_in.data[pos++];
        }
        szbuf[si] = '\0';
        if (pos + 1 >= raw_in.len || raw_in.data[pos] != '\r' || raw_in.data[pos + 1] != '\n') {
            printf("{\"type\":\"error\",\"code\":\"BAD_CHUNK\",\"offset\":%zu}\n", pos);
            free(raw_in.data);
            free(decoded.data);
            return 1;
        }
        pos += 2;
        char *endp = NULL;
        unsigned long long csz = strtoull(szbuf, &endp, 16);
        if (!endp || *endp != '\0') {
            printf("{\"type\":\"error\",\"code\":\"BAD_CHUNK_SIZE\",\"offset\":%zu}\n", pos);
            free(raw_in.data);
            free(decoded.data);
            return 1;
        }
        if (csz == 0) break;
        if (pos + (size_t)csz + 2 > raw_in.len) {
            printf("{\"type\":\"error\",\"code\":\"TRUNCATED_CHUNK\",\"offset\":%zu}\n", pos);
            free(raw_in.data);
            free(decoded.data);
            return 1;
        }
        db_push(&decoded, raw_in.data + pos, (size_t)csz);
        pos += (size_t)csz + 2;
    }

    /* Parse decoded buffer: fixed line buffer (512B!) + full blob copy + slow search */
    uint64_t events = 0, blobs = 0;
    char ev_name[256] = "message";
    char ev_id[256] = "";
    DynBuf ev_data = {0};
    int has_data = 0;

    size_t dp = 0;
    while (dp < decoded.len) {
        char line[512];
        size_t li = 0;
        while (dp < decoded.len && decoded.data[dp] != '\n') {
            if (decoded.data[dp] != '\r') {
                line[li++] = (char)decoded.data[dp];
            }
            dp++;
        }
        if (dp < decoded.len && decoded.data[dp] == '\n') dp++;
        line[li] = '\0';

        if (li == 0) {
            if (has_data) {
                if (!bench_mode) {
                    fputs("{\"type\":\"sse\",\"event\":", stdout);
                    write_json_str(stdout, (const uint8_t *)ev_name, strlen(ev_name));
                    fputs(",\"id\":", stdout);
                    write_json_str(stdout, (const uint8_t *)ev_id, strlen(ev_id));
                    fputs(",\"data\":", stdout);
                    write_json_str(stdout, ev_data.data ? ev_data.data : (const uint8_t *)"", ev_data.len);
                    fputs("}\n", stdout);
                }
                events++;
                ev_data.len = 0;
                has_data = 0;
            }
            strcpy(ev_name, "message");
            ev_id[0] = '\0';
            continue;
        }
        if (line[0] == ':') continue;
        char *colon = strchr(line, ':');
        char *val = "";
        if (colon) {
            *colon = '\0';
            val = colon + 1;
            while (*val == ' ') val++;
        }
        if (strcmp(line, "event") == 0) {
            strncpy(ev_name, val, sizeof(ev_name) - 1);
            ev_name[sizeof(ev_name) - 1] = '\0';
        } else if (strcmp(line, "id") == 0) {
            strncpy(ev_id, val, sizeof(ev_id) - 1);
            ev_id[sizeof(ev_id) - 1] = '\0';
        } else if (strcmp(line, "data") == 0) {
            if (has_data) {
                uint8_t nl = '\n';
                db_push(&ev_data, &nl, 1);
            }
            db_push(&ev_data, (const uint8_t *)val, strlen(val));
            has_data = 1;
        } else if (strcmp(line, "binary") == 0) {
            char mark[160];
            int mn = snprintf(mark, sizeof(mark), "\r\n--%s--\r\n", val);
            /* Naive linear byte search + full copy into extra heap buffer */
            size_t start = dp;
            size_t found = (size_t)-1;
            for (size_t k = dp; k + (size_t)mn <= decoded.len; ++k) {
                if (memcmp(decoded.data + k, mark, (size_t)mn) == 0) {
                    found = k;
                    break;
                }
            }
            if (found == (size_t)-1) {
                printf("{\"type\":\"error\",\"code\":\"UNCLOSED_BLOB\",\"offset\":%zu}\n", dp);
                free(raw_in.data);
                free(decoded.data);
                free(ev_data.data);
                return 1;
            }
            size_t blen = found - start;
            uint8_t *bcopy = (uint8_t *)malloc(blen ? blen : 1);
            memcpy(bcopy, decoded.data + start, blen);
            /* Extra artificial quadratic-ish pass? No, simple repeated slow hash loop */
            uint64_t h = fnv_bytes(0xcbf29ce484222325ULL, bcopy, blen);
            free(bcopy);
            if (!bench_mode) {
                fputs("{\"type\":\"blob\",\"boundary\":", stdout);
                write_json_str(stdout, (const uint8_t *)val, strlen(val));
                printf(",\"bytes\":%zu,\"hash\":\"%016llx\"}\n", blen, (unsigned long long)h);
            }
            blobs++;
            dp = found + (size_t)mn;
        }
    }

    double sec = now_sec() - t0;
    uint64_t rss = get_max_rss();
    if (show_stats || bench_mode) {
        double mb_s = sec > 0.0 ? ((double)decoded.len / (1024.0 * 1024.0)) / sec : 0.0;
        FILE *out = bench_mode ? stdout : stderr;
        fprintf(out, "{\"events\":%llu,\"blobs\":%llu,\"decoded_bytes\":%zu,\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
                (unsigned long long)events, (unsigned long long)blobs, decoded.len, sec, mb_s, (unsigned long long)rss);
    }
    free(raw_in.data);
    free(decoded.data);
    free(ev_data.data);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "gen") == 0) {
        if (argc != 5) return 2;
        return cmd_gen(argv[2], atoi(argv[3]), (uint64_t)strtoull(argv[4], NULL, 10));
    }
    if (argc >= 2 && strcmp(argv[1], "bench") == 0) {
        const char *tmp = "bench_stream.http";
        if (cmd_gen(tmp, 32, 20261208ULL) != 0) return 1;
        FILE *fp = fopen(tmp, "rb");
        if (!fp) return 1;
        ChunkSpec cs;
        parse_chunk_spec("65536", &cs);
        int rc = run_parse(fp, &cs, 1, 1);
        fclose(fp);
        remove(tmp);
        return rc;
    }

    ChunkSpec cs;
    parse_chunk_spec("4096", &cs);
    int stats = 0;
    const char *in_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--chunk-spec") == 0) {
            if (i + 1 >= argc) return 2;
            free(cs.flist);
            if (parse_chunk_spec(argv[++i], &cs) != 0) return 2;
        } else if (strcmp(argv[i], "--stats") == 0) {
            stats = 1;
        } else if (argv[i][0] == '-') {
            return 2;
        } else {
            in_path = argv[i];
        }
    }
    FILE *fp = stdin;
    if (in_path) {
        fp = fopen(in_path, "rb");
        if (!fp) {
            free(cs.flist);
            return 1;
        }
    }
    int rc = run_parse(fp, &cs, stats, 0);
    if (in_path) fclose(fp);
    free(cs.flist);
    return rc;
}
