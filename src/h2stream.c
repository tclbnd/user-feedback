#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#if defined(__APPLE__)
#include <mach/mach.h>
#endif

/* ================= constants ================= */

#define FNV_OFFSET       0xcbf29ce484222325ULL
#define FNV_PRIME        0x100000001b3ULL

#define MAX_CONNS        64
#define MAX_FRAME_SIZE   16384u
#define MAX_WINDOW       2147483647u
#define INIT_WINDOW      65535u
#define FRAME_HDR_LEN    9u
#define MUX_HDR_LEN      6u

#define FLAG_END_STREAM  0x01u
#define FLAG_ACK         0x01u
#define FLAG_END_HEADERS 0x04u
#define FLAG_PADDED      0x08u
#define FLAG_PRIORITY    0x20u

#define T_DATA           0x0u
#define T_HEADERS        0x1u
#define T_PRIORITY       0x2u
#define T_RST_STREAM     0x3u
#define T_SETTINGS       0x4u
#define T_PING           0x6u
#define T_GOAWAY         0x7u
#define T_WINDOW_UPDATE  0x8u
#define T_CONTINUATION   0x9u

/* ================= utilities ================= */

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= FNV_PRIME; }
    return h;
}

static uint32_t be24(const uint8_t *p) {
    return ((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | (uint32_t)p[2];
}

static uint32_t be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  | (uint32_t)p[3];
}

static uint16_t be16(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

/* ============ closed-stream id set (open addressing, u32 keys) ============ */

typedef struct {
    uint32_t *keys;
    size_t    len;
    size_t    cap;
} idset_t;

static int idset_put(idset_t *s, uint32_t k) {
    if (s->cap == 0 || (s->len + 1u) * 10u >= s->cap * 7u) {
        size_t ncap = s->cap ? s->cap * 2u : 16u;
        uint32_t *nk = (uint32_t *)calloc(ncap, sizeof(uint32_t));
        if (!nk) return 0;
        for (size_t i = 0; i < s->cap; ++i) {
            uint32_t x = s->keys[i];
            if (x) {
                size_t j = (size_t)(x % (uint32_t)ncap);
                while (nk[j]) j = (j + 1u) & (ncap - 1u);
                nk[j] = x;
            }
        }
        free(s->keys);
        s->keys = nk;
        s->cap = ncap;
    }
    size_t j = (size_t)(k % (uint32_t)s->cap);
    while (s->keys[j]) {
        if (s->keys[j] == k) return 1;
        j = (j + 1u) & (s->cap - 1u);
    }
    s->keys[j] = k;
    ++s->len;
    return 1;
}

static int idset_has(const idset_t *s, uint32_t k) {
    if (s->cap == 0) return 0;
    size_t j = (size_t)(k % (uint32_t)s->cap);
    while (s->keys[j]) {
        if (s->keys[j] == k) return 1;
        j = (j + 1u) & (s->cap - 1u);
    }
    return 0;
}

static void idset_free(idset_t *s) {
    free(s->keys);
    s->keys = NULL;
    s->len = 0;
    s->cap = 0;
}

/* ================= parser state ================= */

typedef struct {
    uint8_t *buf;        /* pending inner-frame bytes of this connection */
    size_t   len;
    size_t   cap;

    int      dead;
    int      hdr_open;   /* inside an unfinished HEADERS+CONTINUATION block */
    uint32_t hdr_stream;
    int      hdr_end_stream;
    uint64_t hdr_hash;   /* FNV over the merged header-block payload */
    size_t   hdr_bytes;

    idset_t  closed;     /* streams that saw END_STREAM or RST_STREAM */
    uint32_t conn_win;
} conn_t;

typedef struct {
    conn_t   conns[MAX_CONNS];

    /* outer multiplexer reassembly (arbitrary byte boundaries) */
    uint8_t  mh[MUX_HDR_LEN];
    size_t   mh_len;
    int      mux_bad;
    uint16_t mux_cid;
    uint32_t mux_total;
    uint32_t mux_seen;

    int      quiet;      /* bench mode: count events instead of printing */
    uint64_t events;
} parser_t;

static void parser_init(parser_t *p, int quiet) {
    memset(p, 0, sizeof(*p));
    p->quiet = quiet;
    for (size_t i = 0; i < MAX_CONNS; ++i) p->conns[i].conn_win = INIT_WINDOW;
}

static void parser_destroy(parser_t *p) {
    for (size_t i = 0; i < MAX_CONNS; ++i) {
        free(p->conns[i].buf);
        idset_free(&p->conns[i].closed);
    }
    memset(p, 0, sizeof(*p));
}

static void emit_event(parser_t *p) {
    if (p->quiet) ++p->events;
}

static void print_simple(int c, uint32_t sid, const char *type, uint32_t len, uint64_t h) {
    printf("{\"conn\":%d,\"stream\":%u,\"type\":\"%s\",\"bytes\":%u,\"fnv64\":\"%016llx\"}\n",
           c, sid, type, len, (unsigned long long)h);
}

static void conn_error(parser_t *p, int c, const char *code) {
    conn_t *cn = &p->conns[c];
    if (cn->dead) return;
    cn->dead = 1;
    cn->hdr_open = 0;
    printf("{\"conn\":%d,\"type\":\"error\",\"code\":\"%s\"}\n", c, code);
}

/* ================= per-connection frame handling ================= */

static void dispatch_frame(parser_t *p, int c, uint32_t flen, uint8_t ftype,
                           uint8_t flags, uint32_t sid, const uint8_t *pl) {
    conn_t *cn = &p->conns[c];

    /* atomic header block: while open, only same-stream CONTINUATION allowed */
    if (cn->hdr_open) {
        if (ftype != T_CONTINUATION || sid != cn->hdr_stream) {
            conn_error(p, c, "BAD_CONTINUATION");
            return;
        }
    } else if (ftype == T_CONTINUATION) {
        conn_error(p, c, "BAD_CONTINUATION");
        return;
    }

    switch (ftype) {
    case T_DATA: {
        if (sid == 0) { conn_error(p, c, "BAD_STREAM"); return; }
        if (idset_has(&cn->closed, sid)) { conn_error(p, c, "STREAM_CLOSED"); return; }
        size_t pad = 0;
        if (flags & FLAG_PADDED) {
            if (flen < 1u) { conn_error(p, c, "BAD_PADDING"); return; }
            pad = pl[0];
            if (pad >= flen) { conn_error(p, c, "BAD_PADDING"); return; }
        }
        size_t data_len = flen - pad - (pad ? 1u : 0u);
        const uint8_t *dp = pl + (pad ? 1u : 0u);
        uint64_t h = fnv1a_update(FNV_OFFSET, dp, data_len);
        if (!p->quiet) {
            printf("{\"conn\":%d,\"stream\":%u,\"type\":\"data\",\"end_stream\":%u,\"bytes\":%zu,\"fnv64\":\"%016llx\"}\n",
                   c, sid, (unsigned)(flags & FLAG_END_STREAM),
                   data_len, (unsigned long long)h);
        }
        emit_event(p);
        if (flags & FLAG_END_STREAM) idset_put(&cn->closed, sid);
        return;
    }

    case T_HEADERS: {
        if (sid == 0) { conn_error(p, c, "BAD_STREAM"); return; }
        if (idset_has(&cn->closed, sid)) { conn_error(p, c, "STREAM_CLOSED"); return; }
        size_t off = 0;
        size_t pad = 0;
        if (flags & FLAG_PADDED) {
            if (flen < 1u) { conn_error(p, c, "BAD_PADDING"); return; }
            pad = pl[0];
            off = 1;
        }
        size_t overhead = off + ((flags & FLAG_PRIORITY) ? 5u : 0u);
        if (pad + overhead > flen) { conn_error(p, c, "BAD_PADDING"); return; }
        if ((flags & FLAG_PRIORITY) && flen >= off + 5u) {
            uint32_t dep = be32(pl + off) & 0x7FFFFFFFu;
            if (dep == sid) { conn_error(p, c, "BAD_PRIORITY"); return; }
        }
        if (flags & FLAG_END_STREAM) idset_put(&cn->closed, sid);

        size_t prio = (flags & FLAG_PRIORITY) ? 5u : 0u;
        size_t frag_len = flen - pad - off - prio;
        const uint8_t *fp = pl + off + prio;
        uint64_t h = fnv1a_update(FNV_OFFSET, fp, frag_len);

        if (flags & FLAG_END_HEADERS) {
            if (!p->quiet) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"headers\",\"end_stream\":%u,\"bytes\":%zu,\"fnv64\":\"%016llx\"}\n",
                       c, sid, (unsigned)(flags & FLAG_END_STREAM),
                       frag_len, (unsigned long long)h);
            }
            emit_event(p);
        } else {
            cn->hdr_open = 1;
            cn->hdr_stream = sid;
            cn->hdr_end_stream = (int)(flags & FLAG_END_STREAM);
            cn->hdr_hash = h;
            cn->hdr_bytes = frag_len;
        }
        return;
    }

    case T_CONTINUATION: {
        cn->hdr_hash = fnv1a_update(cn->hdr_hash, pl, flen);
        cn->hdr_bytes += flen;
        if (flags & FLAG_END_HEADERS) {
            if (!p->quiet) {
                printf("{\"conn\":%d,\"stream\":%u,\"type\":\"headers\",\"end_stream\":%u,\"bytes\":%zu,\"fnv64\":\"%016llx\"}\n",
                       c, cn->hdr_stream, (unsigned)cn->hdr_end_stream,
                       cn->hdr_bytes, (unsigned long long)cn->hdr_hash);
            }
            emit_event(p);
            cn->hdr_open = 0;
        }
        return;
    }

    case T_PRIORITY: {
        if (sid == 0) { conn_error(p, c, "BAD_STREAM"); return; }
        if (flen != 5u) { conn_error(p, c, "BAD_CONTROL"); return; }
        uint32_t dep = be32(pl) & 0x7FFFFFFFu;
        if (dep == sid) { conn_error(p, c, "BAD_PRIORITY"); return; }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "priority", flen, h);
        emit_event(p);
        return;
    }

    case T_RST_STREAM: {
        if (sid == 0) { conn_error(p, c, "BAD_STREAM"); return; }
        if (flen != 4u) { conn_error(p, c, "BAD_CONTROL"); return; }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "rst_stream", flen, h);
        emit_event(p);
        idset_put(&cn->closed, sid);
        return;
    }

    case T_SETTINGS: {
        if (sid != 0) { conn_error(p, c, "BAD_CONTROL"); return; }
        if (flags & FLAG_ACK) {
            if (flen != 0u) { conn_error(p, c, "BAD_CONTROL"); return; }
        } else if (flen % 6u != 0u) {
            conn_error(p, c, "BAD_CONTROL");
            return;
        }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "settings", flen, h);
        emit_event(p);
        return;
    }

    case T_PING: {
        if (sid != 0 || flen != 8u) { conn_error(p, c, "BAD_CONTROL"); return; }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "ping", flen, h);
        emit_event(p);
        return;
    }

    case T_GOAWAY: {
        if (sid != 0 || flen < 8u) { conn_error(p, c, "BAD_CONTROL"); return; }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "goaway", flen, h);
        emit_event(p);
        return;
    }

    case T_WINDOW_UPDATE: {
        if (flen != 4u) { conn_error(p, c, "BAD_CONTROL"); return; }
        uint32_t inc = be32(pl) & 0x7FFFFFFFu;
        if (inc == 0u) { conn_error(p, c, "FLOW_OVERFLOW"); return; }
        if (sid == 0) {
            if ((uint32_t)cn->conn_win + inc > MAX_WINDOW) {
                conn_error(p, c, "FLOW_OVERFLOW");
                return;
            }
            cn->conn_win += inc;
        }
        uint64_t h = fnv1a_update(FNV_OFFSET, pl, flen);
        if (!p->quiet) print_simple(c, sid, "window_update", flen, h);
        emit_event(p);
        return;
    }

    default:
        /* unknown frame type outside an open header block: skip payload */
        return;
    }
}

/* drain every complete frame currently buffered for one connection */
static void conn_drain(parser_t *p, int c) {
    conn_t *cn = &p->conns[c];
    size_t pos = 0;
    while (!cn->dead && pos + FRAME_HDR_LEN <= cn->len) {
        const uint8_t *b = cn->buf + pos;
        uint32_t flen = be24(b);
        uint8_t  ftype = b[3];
        uint8_t  flags = b[4];
        uint32_t sid = be32(b + 5) & 0x7FFFFFFFu;
        if (pos + FRAME_HDR_LEN + flen > cn->len) break; /* partial payload */
        const uint8_t *pl = b + FRAME_HDR_LEN;
        pos += FRAME_HDR_LEN + flen;
        if (flen > MAX_FRAME_SIZE) {
            conn_error(p, c, "FRAME_TOO_LARGE");
            break;
        }
        dispatch_frame(p, c, flen, ftype, flags, sid, pl);
    }
    if (pos > 0) {
        memmove(cn->buf, cn->buf + pos, cn->len - pos);
        cn->len -= pos;
    }
}

static int conn_append(parser_t *p, int c, const uint8_t *data, size_t n) {
    conn_t *cn = &p->conns[c];
    if (cn->dead) return 0;
    if (cn->len + n > cn->cap) {
        size_t ncap = cn->cap ? cn->cap : 256u;
        while (cn->len + n > ncap) ncap *= 2u;
        uint8_t *nb = (uint8_t *)realloc(cn->buf, ncap);
        if (!nb) return -1;
        cn->buf = nb;
        cn->cap = ncap;
    }
    memcpy(cn->buf + cn->len, data, n);
    cn->len += n;
    conn_drain(p, c);
    return 0;
}

/* ================= outer multiplexer, fully streaming ================= */

/* returns 0 to continue, 1 on fatal outer error */
static int parser_feed(parser_t *p, const uint8_t *data, size_t n) {
    while (n > 0) {
        if (p->mux_bad) return 1;

        if (p->mux_total == 0) {
            /* collecting a 6-byte outer header across arbitrary boundaries */
            size_t take = MUX_HDR_LEN - p->mh_len;
            if (take > n) take = n;
            memcpy(p->mh + p->mh_len, data, take);
            p->mh_len += take;
            data += take;
            n -= take;
            if (p->mh_len < MUX_HDR_LEN) return 0;

            if (p->mh[0] != 'H' || p->mh[1] != '2') {
                printf("{\"conn\":-1,\"type\":\"error\",\"code\":\"BAD_MUX\"}\n");
                p->mux_bad = 1;
                return 1;
            }
            uint16_t cid = be16(p->mh + 2);
            uint16_t clen = be16(p->mh + 4);
            if (cid >= MAX_CONNS) {
                printf("{\"conn\":-1,\"type\":\"error\",\"code\":\"BAD_MUX\"}\n");
                p->mux_bad = 1;
                return 1;
            }
            p->mux_cid = cid;
            p->mux_total = clen;
            p->mux_seen = 0;
            p->mh_len = 0;
            if (clen == 0) {
                p->mux_total = 0;
                continue;
            }
        }

        uint32_t remain = p->mux_total - p->mux_seen;
        size_t take = (remain < (uint32_t)n) ? (size_t)remain : n;
        if (conn_append(p, p->mux_cid, data, take) != 0) return 1;
        data += take;
        n -= take;
        p->mux_seen += (uint32_t)take;
        if (p->mux_seen == p->mux_total) {
            p->mux_total = 0;
            p->mux_seen = 0;
        }
    }
    return 0;
}

static int parser_finish(parser_t *p) {
    if (p->mux_bad) return 1;
    if (p->mh_len > 0 || p->mux_total > 0) {
        printf("{\"conn\":-1,\"type\":\"error\",\"code\":\"TRUNCATED\"}\n");
        return 1;
    }
    for (int c = 0; c < MAX_CONNS; ++c) {
        conn_t *cn = &p->conns[c];
        if (cn->dead) continue;
        if (cn->len > 0 || cn->hdr_open) {
            printf("{\"conn\":%d,\"type\":\"error\",\"code\":\"TRUNCATED\"}\n", c);
            cn->dead = 1;
        }
    }
    return 0;
}

/* ================= parse command ================= */

static int parse_file(FILE *fp, size_t chunk_size, int rand_max, uint64_t seed,
                      int report_rss) {
    parser_t p;
    parser_init(&p, 0);

    enum { READ_CAP = 1 << 16 };
    uint8_t *tmp = (uint8_t *)malloc(READ_CAP);
    if (!tmp) { parser_destroy(&p); return 1; }
    int random_chunks = (rand_max > 0);
    int rc = 0;

    for (;;) {
        size_t want;
        if (random_chunks) {
            seed = seed * 6364136223846793005ULL + 1442695040888963407ULL;
            uint32_t rv = (uint32_t)(seed >> 33);
            want = (size_t)(rv % (uint32_t)rand_max) + 1u;
            if (want > READ_CAP) want = READ_CAP;
        } else {
            want = (chunk_size > 0 && chunk_size <= READ_CAP) ? chunk_size : READ_CAP;
        }
        size_t got = fread(tmp, 1, want, fp);
        if (got == 0) break;
        if (parser_feed(&p, tmp, got) != 0) { rc = 1; break; }
    }
    if (rc == 0) rc = parser_finish(&p);

    if (report_rss) {
        long peak_kib = -1;
#if defined(__APPLE__)
        struct mach_task_basic_info info;
        mach_msg_type_number_t cnt = MACH_TASK_BASIC_INFO_COUNT;
        if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                      (task_info_t)&info, &cnt) == KERN_SUCCESS) {
            peak_kib = (long)(info.resident_size / 1024UL);
        }
#elif defined(__FreeBSD__) || defined(__OpenBSD__) || defined(__NetBSD__)
        struct rusage ru;
        if (getrusage(RUSAGE_SELF, &ru) == 0) peak_kib = ru.ru_maxrss;
#elif defined(__linux__)
        FILE *sf = fopen("/proc/self/status", "r");
        if (sf) {
            char line[128];
            while (fgets(line, sizeof(line), sf)) {
                if (strncmp(line, "VmHWM:", 6) == 0) {
                    peak_kib = strtol(line + 6, NULL, 10);
                    break;
                }
            }
            fclose(sf);
        }
#endif
        if (peak_kib >= 0) fprintf(stderr, "peak_rss_kib=%ld\n", peak_kib);
    }

    free(tmp);
    parser_destroy(&p);
    return rc;
}

/* ================= real benchmark ================= */

static void bench_emit_frame(uint8_t *out, size_t *n, uint16_t cid,
                             uint8_t ftype, uint8_t flags, uint32_t sid,
                             const uint8_t *pl, uint32_t plen) {
    uint16_t inner = (uint16_t)(FRAME_HDR_LEN + plen);
    size_t total = (size_t)MUX_HDR_LEN + inner;
    out[0] = 'H'; out[1] = '2';
    out[2] = (uint8_t)(cid >> 8); out[3] = (uint8_t)cid;
    out[4] = (uint8_t)(inner >> 8); out[5] = (uint8_t)inner;
    out[6] = (uint8_t)(plen >> 16); out[7] = (uint8_t)(plen >> 8); out[8] = (uint8_t)plen;
    out[9] = ftype;
    out[10] = flags;
    out[11] = (uint8_t)(sid >> 24); out[12] = (uint8_t)(sid >> 16);
    out[13] = (uint8_t)(sid >> 8);  out[14] = (uint8_t)sid;
    if (plen) memcpy(out + 15, pl, plen);
    *n = total;
}

static int run_bench(void) {
    const size_t TARGET = 32UL * 1024UL * 1024UL;
    parser_t p;
    parser_init(&p, 1);

    enum { GEN_CAP = 1 << 16 };
    uint8_t *gen = (uint8_t *)malloc(GEN_CAP);
    if (!gen) { parser_destroy(&p); return 1; }

    uint8_t payload[64];
    memset(payload, 'h', sizeof(payload));
    static const uint8_t settings_pl[6] = {0, 1, 0, 0, 0, 0};
    static const uint8_t ping_pl[8] = {1, 2, 3, 4, 5, 6, 7, 8};

    size_t pos = 0;
    uint32_t seq = 0;
    uint32_t next_stream[MAX_CONNS];
    for (size_t i = 0; i < MAX_CONNS; ++i) next_stream[i] = 1u;
    double t0 = now_sec();

    while (pos < TARGET) {
        size_t n = 0;
        size_t remain = TARGET - pos;

        if (remain >= MUX_HDR_LEN + FRAME_HDR_LEN + 64u) {
            uint16_t cid = (uint16_t)(seq % 8u);
            uint32_t r = seq % 10u;
            if (r < 6u) {
                /* fresh, never-reused stream id keeps the flow valid */
                uint32_t sid = next_stream[cid];
                next_stream[cid] += 2u;
                uint8_t flags = (r == 0u) ? FLAG_END_STREAM : 0u;
                bench_emit_frame(gen, &n, cid, T_DATA, flags, sid, payload, 64u);
            } else if (r < 8u) {
                uint32_t sid = next_stream[cid];
                next_stream[cid] += 2u;
                uint8_t flags = (uint8_t)(FLAG_END_HEADERS |
                                          (r == 7u ? FLAG_END_STREAM : 0u));
                bench_emit_frame(gen, &n, cid, T_HEADERS, flags, sid, payload, 64u);
            } else if (r == 8u) {
                bench_emit_frame(gen, &n, cid, T_SETTINGS, 0, 0, settings_pl, 6u);
            } else {
                bench_emit_frame(gen, &n, cid, T_PING, 0, 0, ping_pl, 8u);
            }
            ++seq;
        } else {
            /* final frame sized so the stream lands exactly on TARGET */
            uint32_t plen = (uint32_t)(remain - MUX_HDR_LEN - FRAME_HDR_LEN);
            bench_emit_frame(gen, &n, 0, T_DATA, FLAG_END_STREAM,
                             next_stream[0], payload, plen);
        }
        if (parser_feed(&p, gen, n) != 0) break;
        pos += n;
    }

    int rc = parser_finish(&p);
    double sec = now_sec() - t0;
    double mib_s = ((double)pos / (1024.0 * 1024.0)) / (sec > 1e-9 ? sec : 1e-9);

    uint64_t digest = fnv1a_update(FNV_OFFSET,
                                   (const uint8_t *)&p.events, sizeof(p.events));
    digest = fnv1a_update(digest, (const uint8_t *)&pos, sizeof(pos));

    printf("{\"ok\":true,\"bytes\":%zu,\"events\":%llu,\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           pos, (unsigned long long)p.events, (unsigned long long)digest, sec, mib_s);

    free(gen);
    parser_destroy(&p);
    return rc;
}

/* ================= entry point ================= */

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    if (strcmp(argv[1], "bench") == 0) {
        setvbuf(stdout, NULL, _IOFBF, 1 << 16);
        return run_bench();
    }
    if (strcmp(argv[1], "parse") == 0 && argc >= 3) {
        size_t chunk = 0;
        int rand_max = 0;
        int report_rss = 0;
        uint64_t seed = 1;
        for (int i = 3; i < argc; ++i) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) {
                chunk = (size_t)strtoull(argv[++i], NULL, 10);
            } else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) {
                seed = (uint64_t)strtoull(argv[++i], NULL, 10);
                rand_max = (int)strtol(argv[++i], NULL, 10);
            } else if (strcmp(argv[i], "--report-rss") == 0) {
                report_rss = 1;
            }
        }
        FILE *fp = (strcmp(argv[2], "-") == 0) ? stdin : fopen(argv[2], "rb");
        if (!fp) return 1;
        setvbuf(stdout, NULL, _IOFBF, 1 << 16);
        int rc = parse_file(fp, chunk, rand_max, seed, report_rss);
        if (fp != stdin) fclose(fp);
        return rc;
    }
    return 2;
}
