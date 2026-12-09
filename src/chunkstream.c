#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

/* =============================== constants =============================== */

#define IO_BUF_SIZE   (256u * 1024u)
#define MAX_CHUNK_BODY (16u * 1024u * 1024u)
#define MAX_SSE_DATA   (1024u * 1024u)
#define MAX_BOUNDARY   128u
/* longest marker: "\r\n--" + 128 + "--\r\n" */
#define PAT_MAX        (MAX_BOUNDARY + 8u)

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

enum { MODE_SSE = 0, MODE_BLOB = 1 };

/* outer chunked-decoder states */
enum {
    O_HDR = 0,        /* accumulating a chunk header line up to CR */
    O_HDR_LF,         /* expecting LF after chunk header CR */
    O_BODY,           /* forwarding chunk body bytes to inner parser */
    O_BODY_CR,        /* expecting CR after chunk body */
    O_BODY_LF,        /* expecting LF after chunk body CR */
    O_BLOB_TRAILER_CR,/* after blob marker: optional explicit trailer CR */
    O_BLOB_TRAILER_LF,/* optional explicit trailer LF */
    O_TRAILER,        /* accumulating a trailer line up to CR */
    O_TRAILER_LF,     /* expecting LF after trailer CR */
    O_DONE
};

/* =============================== utilities =============================== */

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

static int hexval(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int lower_ascii(int c) {
    return (c >= 'A' && c <= 'Z') ? c + ('a' - 'A') : c;
}

static uint64_t fnv_bytes(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

/*
 * JSON string writer with streaming UTF-8 validation.
 *
 * Invalid byte sequences are replaced with U+FFFD using the WHATWG
 * "maximal subpart of an ill-formed subsequence" rule, which is exactly
 * what Python's bytes.decode("utf-8", "replace") produces:
 *   - a lead byte whose expected continuation run is truncated at the end
 *     yields one replacement for the whole truncated run;
 *   - a lead byte followed by a non-continuation yields one replacement for
 *     the lead alone, then processing resumes at the next byte;
 *   - each stray continuation byte yields its own replacement.
 * Only '"', '\\' and 0x00..0x1F are JSON-escaped; valid non-ASCII UTF-8 is
 * emitted verbatim.
 */
static void write_json_str(FILE *fp, const uint8_t *s, size_t n) {
    static const uint8_t REPL[3] = {0xEF, 0xBF, 0xBD};
    fputc('"', fp);
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80u) {
            switch (c) {
            case '"':  fputs("\\\"", fp); break;
            case '\\': fputs("\\\\", fp); break;
            case '\b': fputs("\\b", fp);  break;
            case '\f': fputs("\\f", fp);  break;
            case '\n': fputs("\\n", fp);  break;
            case '\r': fputs("\\r", fp);  break;
            case '\t': fputs("\\t", fp);  break;
            default:
                if (c < 0x20u) fprintf(fp, "\\u%04x", (unsigned)c);
                else fputc((int)c, fp);
            }
            i++;
            continue;
        }

        int need;
        if ((c & 0xE0u) == 0xC0u)      need = 2;
        else if ((c & 0xF0u) == 0xE0u) need = 3;
        else if ((c & 0xF8u) == 0xF0u) need = 4;
        else { fwrite(REPL, 1, 3, fp); i++; continue; }  /* stray continuation */

        /* Count available continuation bytes (up to need-1). */
        int have = 0;
        while (have < need - 1 && i + 1 + (size_t)have < n
               && (s[i + 1 + (size_t)have] & 0xC0u) == 0x80u) {
            have++;
        }

        if (have < need - 1) {
            /* Truncated at end of input: one replacement for the whole
             * incomplete subsequence (lead + available continuations). */
            fwrite(REPL, 1, 3, fp);
            i += 1 + (size_t)have;
            continue;
        }

        /* All continuation bytes present; validate the code point. */
        int valid = 1;
        uint32_t cp = 0;
        if (need == 2) {
            cp = (uint32_t)(s[i] & 0x1Fu) << 6 | (s[i + 1] & 0x3Fu);
            if (cp < 0x80u) valid = 0;
        } else if (need == 3) {
            cp = (uint32_t)(s[i] & 0x0Fu) << 12
               | (uint32_t)(s[i + 1] & 0x3Fu) << 6
               | (uint32_t)(s[i + 2] & 0x3Fu);
            if (cp < 0x800u || (cp >= 0xD800u && cp <= 0xDFFFu)) valid = 0;
        } else {
            cp = (uint32_t)(s[i] & 0x07u) << 18
               | (uint32_t)(s[i + 1] & 0x3Fu) << 12
               | (uint32_t)(s[i + 2] & 0x3Fu) << 6
               | (uint32_t)(s[i + 3] & 0x3Fu);
            if (cp < 0x10000u || cp > 0x10FFFFu) valid = 0;
        }
        if (valid) {
            fwrite(s + i, 1, (size_t)need, fp);
            i += (size_t)need;
        } else {
            /* Illegal code point (overlong / surrogate / out of range):
             * replace the lead only, continuations re-scan as strays. */
            fwrite(REPL, 1, 3, fp);
            i++;
        }
    }
    fputc('"', fp);
}

/* ============================== chunk specs ============================== */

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
        if (!cs->flist) { fclose(fp); return -1; }
        unsigned long long v = 0;
        while (fscanf(fp, "%llu", &v) == 1) {
            if (v < 1 || v > 16777216ULL) {
                fclose(fp);
                free(cs->flist);
                cs->flist = NULL;
                return -1;
            }
            if (cs->flen == cap) {
                size_t ncap = cap * 2;
                size_t *nf = (size_t *)realloc(cs->flist, ncap * sizeof(size_t));
                if (!nf) { fclose(fp); free(cs->flist); cs->flist = NULL; return -1; }
                cs->flist = nf;
                cap = ncap;
            }
            cs->flist[cs->flen++] = (size_t)v;
        }
        fclose(fp);
        if (cs->flen == 0) {
            free(cs->flist);
            cs->flist = NULL;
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

/* ============================ stream generation ========================== */

static void emit_chunked(FILE *fp, const uint8_t *data, size_t len, uint64_t *rng) {
    size_t off = 0;
    while (off < len) {
        *rng = (*rng) * 6364136223846793005ULL + 1442695040888963407ULL;
        size_t sz = 1024 + (size_t)((*rng >> 20) % 7168);
        if (sz > len - off) sz = len - off;
        fprintf(fp, "%zx\r\n", sz);
        if (fwrite(data + off, 1, sz, fp) != sz) return;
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
    if (!blob) { fclose(fp); return 1; }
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
        /* Embed a fake boundary prefix inside the blob payload */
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
    if (fclose(fp) != 0) return 1;
    printf("{\"ok\":true,\"path\":\"%s\",\"approx_bytes\":%zu}\n", path, written);
    return 0;
}

/* ============================= dynamic buffers =========================== */

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} DynBuf;

static int db_reserve(DynBuf *b, size_t extra) {
    if (b->len + extra <= b->cap) return 0;
    size_t nc = b->cap ? b->cap : 64;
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

static int db_push(DynBuf *b, const uint8_t *p, size_t n) {
    if (db_reserve(b, n)) return -1;
    if (n) memcpy(b->data + b->len, p, n);
    b->len += n;
    return 0;
}

static int db_push1(DynBuf *b, uint8_t c) {
    return db_push(b, &c, 1);
}

static int db_set(DynBuf *b, const uint8_t *p, size_t n) {
    b->len = 0;
    return db_push(b, p, n);
}

static void db_free(DynBuf *b) {
    free(b->data);
    b->data = NULL;
    b->len = b->cap = 0;
}

/* ========================== KMP for blob markers ========================= */

static void kmp_pi(const uint8_t *p, size_t m, size_t *pi) {
    if (m == 0) return;
    pi[0] = 0;
    for (size_t i = 1; i < m; i++) {
        size_t j = pi[i - 1];
        while (j && p[i] != p[j]) j = pi[j - 1];
        if (p[i] == p[j]) j++;
        pi[i] = j;
    }
}

static size_t build_marker(uint8_t *out, const uint8_t *b, size_t blen, int crlf_prefix) {
    size_t k = 0;
    if (crlf_prefix) { out[k++] = '\r'; out[k++] = '\n'; }
    out[k++] = '-';
    out[k++] = '-';
    memcpy(out + k, b, blen);
    k += blen;
    out[k++] = '-';
    out[k++] = '-';
    out[k++] = '\r';
    out[k++] = '\n';
    return k;
}

/* =============================== the parser ============================== */

typedef struct {
    uint8_t boundary[MAX_BOUNDARY];
    size_t boundary_len;
    uint8_t p[PAT_MAX];          /* \r\n--B--\r\n (non-empty body marker)  */
    size_t  p_len;
    uint8_t q[PAT_MAX];          /* --B--\r\n    (zero-length body marker) */
    size_t  q_len;
    size_t  q_pi[PAT_MAX];
    size_t  p_pi[PAT_MAX];
    uint8_t hold[PAT_MAX + 1];   /* bytes tentatively matching a marker    */
    size_t  hold_len;
    size_t  state;               /* KMP match length against p             */
    size_t  q_state;             /* match length against q at body start   */
    int     start_phase;         /* 1 until the q-at-start attempt fails   */
    uint64_t hash;
    size_t  bytes;
} BlobState;

/* =============================== the parser ============================== */

typedef struct {
    uint8_t in[IO_BUF_SIZE];
    size_t in_len;
    size_t in_pos;
    size_t total_read;
    int outer;
    unsigned long long chunk_remain;
    DynBuf hdr;                  /* current chunk-header / trailer line */
    int mode;                    /* MODE_SSE / MODE_BLOB */
    DynBuf line;                 /* current SSE line (no line ending) */
    DynBuf ev_name;              /* empty means the default "message" */
    DynBuf ev_id;
    DynBuf ev_data;
    int has_data;
    int pending_cr;              /* a CR awaits a possible LF */
    int blob_closed;             /* a closing marker was just matched */
    BlobState blob;
    int fatal;
    int bench;
    uint64_t events;
    uint64_t blobs;
    uint64_t decoded;
    uint64_t inner_off;          /* logical decoded-byte position */
} Parser;

static int ps_fail(Parser *ps, const char *code) {
    /*
     * Report the logical decoded-byte position, which is a property of the
     * message itself and therefore identical under every read chunking.
     */
    printf("{\"type\":\"error\",\"code\":\"%s\",\"offset\":%llu}\n",
           code, (unsigned long long)ps->inner_off);
    fflush(stdout);
    ps->fatal = 1;
    return -1;
}

static void emit_sse(Parser *ps) {
    fputs("{\"type\":\"sse\",\"event\":", stdout);
    if (ps->ev_name.len) write_json_str(stdout, ps->ev_name.data, ps->ev_name.len);
    else fputs("\"message\"", stdout);
    fputs(",\"id\":", stdout);
    write_json_str(stdout, ps->ev_id.data, ps->ev_id.len);
    fputs(",\"data\":", stdout);
    write_json_str(stdout, ps->ev_data.data, ps->ev_data.len);
    fputs("}\n", stdout);
}

static void blob_flush_hold(Parser *ps) {
    BlobState *z = &ps->blob;
    if (z->hold_len) {
        z->hash = fnv_bytes(z->hash, z->hold, z->hold_len);
        z->bytes += z->hold_len;
        z->hold_len = 0;
    }
}

static void blob_finish(Parser *ps) {
    BlobState *z = &ps->blob;
    if (!ps->bench) {
        fputs("{\"type\":\"blob\",\"boundary\":", stdout);
        write_json_str(stdout, z->boundary, z->boundary_len);
        printf(",\"bytes\":%zu,\"hash\":\"%016llx\"}\n",
               z->bytes, (unsigned long long)z->hash);
    }
    ps->blobs++;
    ps->mode = MODE_SSE;
    ps->line.len = 0;
    ps->pending_cr = 0;
    ps->blob_closed = 1;
}

static int blob_begin(Parser *ps, const uint8_t *b, size_t blen) {
    BlobState *z = &ps->blob;
    memset(z, 0, sizeof(*z));
    memcpy(z->boundary, b, blen);
    z->boundary_len = blen;
    z->p_len = build_marker(z->p, b, blen, 1);
    z->q_len = build_marker(z->q, b, blen, 0);
    kmp_pi(z->p, z->p_len, z->p_pi);
    kmp_pi(z->q, z->q_len, z->q_pi);
    z->hash = FNV_OFFSET;
    z->start_phase = 1;
    ps->mode = MODE_BLOB;
    ps->line.len = 0;
    return 0;
}

/*
 * Feed raw blob bytes.
 *
 * Closing markers:
 *   q = "--B--\r\n"       (body length == 0; valid only at blob offset 0)
 *   p = "\r\n--B--\r\n"   (body length > 0; the leading CR LF is marker)
 *
 * Two independent KMP automata run over the same byte stream:
 *   - q_state tracks a q match that must begin at the very first blob byte;
 *     once it falls to zero after at least one byte, q can never succeed.
 *   - state tracks a p match that may begin anywhere.
 *
 * Bytes are appended to hold[] and only the suffix needed by a possible
 * match is retained; everything before that suffix is confirmed body and
 * folded into the FNV-1a hash.  Because q[0] == '-' and p[0] == CR are
 * distinct, a retained q-prefix cannot be a p-prefix and vice versa, so the
 * required retention is max(q_state, state).  All automaton state lives in
 * BlobState and survives feed-call boundaries, which guarantees identical
 * output for every possible chunking of the input.
 *
 * When a marker completes, blob_finish flips the parser back to SSE mode
 * and sets blob_closed; the outer chunked layer then handles the marker's
 * final CR LF (which is also the chunk trailer) via O_BLOB_TRAILER_*.
 */
static size_t blob_feed(Parser *ps, const uint8_t *d, size_t n) {
    BlobState *z = &ps->blob;
    size_t i = 0;
    while (i < n) {
        uint8_t c = d[i];

        if (z->start_phase) {
            size_t qs = z->q_state;
            while (qs && z->q[qs] != c) qs = z->q_pi[qs - 1];
            if (qs < z->q_len && z->q[qs] == c) qs++;
            z->q_state = qs;
            if (qs == 0) z->start_phase = 0;  /* q can no longer match */
        }

        size_t st = z->state;
        while (st && z->p[st] != c) st = z->p_pi[st - 1];
        if (z->p[st] == c) st++;
        z->state = st;

        if (z->hold_len == sizeof(z->hold)) {
            /* Should be unreachable: retention is bounded by the longest
             * marker, but fail loudly rather than overflow if it happens. */
            ps_fail(ps, "INTERNAL");
            return i;
        }
        z->hold[z->hold_len++] = c;
        i++;
        ps->inner_off++;

        if (z->start_phase && z->q_state == z->q_len) {
            z->hold_len = 0;                 /* q marker is not body */
            blob_finish(ps);
            return i;
        }
        if (st == z->p_len) {
            z->hold_len -= z->p_len;         /* p marker is not body */
            blob_flush_hold(ps);
            blob_finish(ps);
            return i;
        }

        /* Retain only bytes that could still start a marker. */
        size_t keep = z->start_phase ? z->q_state : 0;
        if (st > keep) keep = st;
        if (z->hold_len > keep) {
            size_t flush_n = z->hold_len - keep;
            z->hash = fnv_bytes(z->hash, z->hold, flush_n);
            z->bytes += flush_n;
            if (keep) memmove(z->hold, z->hold + flush_n, keep);
            z->hold_len = keep;
        }
    }
    return i;
}

/* Process one complete SSE line (line ending already stripped). */
static int sse_line_end(Parser *ps) {
    DynBuf *L = &ps->line;
    if (L->len == 0) {
        if (ps->has_data) {
            if (!ps->bench) emit_sse(ps);
            ps->events++;
            ps->ev_data.len = 0;
            ps->has_data = 0;
            ps->ev_name.len = 0;       /* reset to default "message" */
            /* id is persistent and intentionally NOT cleared */
        } else {
            ps->ev_name.len = 0;
        }
        L->len = 0;
        return 0;
    }
    if (L->data[0] == ':') {           /* comment line */
        L->len = 0;
        return 0;
    }

    size_t colon = 0;
    while (colon < L->len && L->data[colon] != ':') colon++;
    const uint8_t *name = L->data;
    size_t nlen = colon;
    const uint8_t *val;
    size_t vlen;
    if (colon == L->len) {
        val = L->data + L->len;
        vlen = 0;
    } else {
        val = L->data + colon + 1;
        vlen = L->len - colon - 1;
        if (vlen && val[0] == ' ') {   /* strip at most one leading space */
            val++;
            vlen--;
        }
    }

    if (nlen == 5 && memcmp(name, "event", 5) == 0) {
        if (db_set(&ps->ev_name, val, vlen)) return ps_fail(ps, "OUT_OF_MEMORY");
    } else if (nlen == 2 && memcmp(name, "id", 2) == 0) {
        int has_nul = 0;
        for (size_t k = 0; k < vlen; k++) if (val[k] == 0) has_nul = 1;
        if (!has_nul) {
            if (db_set(&ps->ev_id, val, vlen)) return ps_fail(ps, "OUT_OF_MEMORY");
        }
    } else if (nlen == 4 && memcmp(name, "data", 4) == 0) {
        size_t extra = vlen + (ps->has_data ? 1u : 0u);
        if (ps->ev_data.len + extra > MAX_SSE_DATA)
            return ps_fail(ps, "DATA_TOO_LARGE");
        if (ps->has_data && db_push1(&ps->ev_data, '\n'))
            return ps_fail(ps, "OUT_OF_MEMORY");
        if (db_push(&ps->ev_data, val, vlen)) return ps_fail(ps, "OUT_OF_MEMORY");
        ps->has_data = 1;
    } else if (nlen == 6 && memcmp(name, "binary", 6) == 0) {
        if (vlen == 0 || vlen > MAX_BOUNDARY) return ps_fail(ps, "BAD_BOUNDARY");
        blob_begin(ps, val, vlen);
    }
    L->len = 0;
    return 0;
}

/* Feed decoded chunk-body bytes to the SSE line parser. */
static size_t sse_feed(Parser *ps, const uint8_t *d, size_t n) {
    size_t i = 0;
    if (ps->pending_cr) {
        ps->pending_cr = 0;
        if (n > 0 && d[0] == '\n') i = 1;   /* CRLF seen as one line ending */
        ps->inner_off += i;
        if (sse_line_end(ps) < 0) return i;
        /* A "binary:" line may have switched to blob mode; stop consuming
         * so inner_feed can route the remaining bytes to blob_feed. */
        if (ps->mode != MODE_SSE) return i;
    }
    while (i < n) {
        uint8_t c = d[i];
        if (c == '\r') {
            ps->pending_cr = 1;
            i++;
            ps->inner_off++;
            if (i < n) {
                ps->pending_cr = 0;
                if (d[i] == '\n') { i++; ps->inner_off++; }
                if (sse_line_end(ps) < 0) return i;
                if (ps->mode != MODE_SSE) return i;
            }
            break;
        }
        if (c == '\n') {
            i++;
            ps->inner_off++;
            if (sse_line_end(ps) < 0) return i;
            if (ps->mode != MODE_SSE) return i;
            continue;
        }
        if (db_push1(&ps->line, c)) { ps_fail(ps, "OUT_OF_MEMORY"); return i; }
        i++;
        ps->inner_off++;
    }
    return i;
}

/*
 * Dispatch decoded chunk-body bytes to the active inner parser.  A single
 * feed call may cross the SSE -> blob transition (the "binary:" line ends
 * and raw body bytes follow immediately), so after the SSE step we re-check
 * the mode and hand the unconsumed remainder to the blob parser.
 */
static size_t inner_feed(Parser *ps, const uint8_t *d, size_t n) {
    size_t off;
    if (ps->mode == MODE_BLOB) {
        return blob_feed(ps, d, n);   /* blob_feed maintains inner_off */
    }
    off = sse_feed(ps, d, n);         /* sse_feed maintains inner_off */
    if (ps->fatal) return off;
    if (ps->mode == MODE_BLOB && off < n) {
        /* "binary:" line ended inside this call; parse the rest as blob. */
        off += blob_feed(ps, d + off, n - off);
    }
    return off;
}

static int process_chunk_header(Parser *ps) {
    const uint8_t *h = ps->hdr.data;
    size_t n = ps->hdr.len;
    if (n == 0) return ps_fail(ps, "BAD_CHUNK");
    size_t i = 0;
    unsigned long long v = 0;
    while (i < n && hexval((int)h[i]) >= 0) {
        if (i >= 8) return ps_fail(ps, "BAD_CHUNK_SIZE");
        v = v * 16ull + (unsigned long long)hexval((int)h[i]);
        i++;
    }
    if (i == 0) return ps_fail(ps, "BAD_CHUNK");
    if (i < n && h[i] != ';') return ps_fail(ps, "BAD_CHUNK");
    if (v > MAX_CHUNK_BODY) return ps_fail(ps, "CHUNK_TOO_LARGE");
    ps->hdr.len = 0;
    ps->chunk_remain = v;
    ps->outer = (v == 0) ? O_TRAILER : O_BODY;
    return 0;
}

static int process_trailer(Parser *ps) {
    const uint8_t *h = ps->hdr.data;
    size_t n = ps->hdr.len;
    ps->hdr.len = 0;
    if (n == 0) {
        /*
         * An empty trailer line terminates the chunked message.  Its CRLF
         * has already been consumed by O_TRAILER / O_TRAILER_LF, so the
         * message is complete here.
         */
        ps->outer = O_DONE;
        return 0;
    }
    size_t colon = 0;
    while (colon < n && h[colon] != ':') colon++;
    if (colon == 0 || colon == n) return ps_fail(ps, "BAD_TRAILER");
    for (size_t i = 0; i < colon; i++) {
        if (h[i] == ' ' || h[i] == '\t') return ps_fail(ps, "BAD_TRAILER");
    }
    size_t v0 = colon + 1, v1 = n;
    while (v0 < v1 && (h[v0] == ' ' || h[v0] == '\t')) v0++;
    while (v1 > v0 && (h[v1 - 1] == ' ' || h[v1 - 1] == '\t')) v1--;

    fputs("{\"type\":\"trailer\",\"name\":\"", stdout);
    for (size_t i = 0; i < colon; i++) fputc(lower_ascii((int)h[i]), stdout);
    fputs("\",\"value\":", stdout);
    write_json_str(stdout, h + v0, v1 - v0);
    fputs("}\n", stdout);
    ps->outer = O_TRAILER;
    return 0;
}

/* Consume as much as possible from the current input buffer. */
static int parser_pump(Parser *ps) {
    while (ps->in_pos < ps->in_len) {
        uint8_t c = ps->in[ps->in_pos];
        switch (ps->outer) {
        case O_HDR:
        case O_TRAILER: {
            int is_hdr = (ps->outer == O_HDR);
            if (c == '\r') {
                ps->outer = is_hdr ? O_HDR_LF : O_TRAILER_LF;
                ps->in_pos++;
            } else if (c == '\n') {
                return ps_fail(ps, is_hdr ? "BAD_CHUNK" : "BAD_TRAILER");
            } else {
                if (db_push1(&ps->hdr, c)) return ps_fail(ps, "OUT_OF_MEMORY");
                ps->in_pos++;
            }
            break;
        }
        case O_HDR_LF:
            if (c != '\n') return ps_fail(ps, "BAD_CHUNK");
            ps->in_pos++;
            if (process_chunk_header(ps) < 0) return -1;
            break;
        case O_BODY: {
            if (ps->chunk_remain == 0) {
                ps->outer = O_BODY_CR;
                break;
            }
            size_t avail = ps->in_len - ps->in_pos;
            size_t want = avail < (size_t)ps->chunk_remain ? avail : (size_t)ps->chunk_remain;
            size_t consumed = inner_feed(ps, ps->in + ps->in_pos, want);
            ps->in_pos += consumed;
            ps->decoded += consumed;
            ps->chunk_remain -= consumed;
            if (ps->fatal) return -1;
            if (ps->blob_closed) {
                /*
                 * blob_feed consumed the whole closing marker including its
                 * final CRLF.  If chunk bytes remain they are SSE content
                 * followed by the normal chunk trailer; otherwise the next
                 * bytes are either an explicit chunk-trailer CRLF or the
                 * next chunk header directly (marker CRLF was the trailer).
                 */
                ps->blob_closed = 0;
                ps->outer = (ps->chunk_remain == 0) ? O_BLOB_TRAILER_CR : O_BODY;
            } else if (ps->chunk_remain == 0) {
                ps->outer = O_BODY_CR;
            }
            break;
        }
        case O_BODY_CR:
            if (c != '\r') return ps_fail(ps, "BAD_CHUNK");
            ps->outer = O_BODY_LF;
            ps->in_pos++;
            break;
        case O_BODY_LF:
            if (c != '\n') return ps_fail(ps, "BAD_CHUNK");
            ps->outer = O_HDR;
            ps->in_pos++;
            break;
        case O_BLOB_TRAILER_CR:
            if (c == '\r') {
                ps->outer = O_BLOB_TRAILER_LF;
                ps->in_pos++;
            } else {
                /* Marker CRLF already served as the chunk trailer. */
                ps->outer = O_HDR;
            }
            break;
        case O_BLOB_TRAILER_LF:
            if (c != '\n') return ps_fail(ps, "BAD_CHUNK");
            ps->outer = O_HDR;
            ps->in_pos++;
            break;
        case O_TRAILER_LF:
            if (c != '\n') return ps_fail(ps, "BAD_TRAILER");
            ps->in_pos++;
            if (process_trailer(ps) < 0) return -1;
            break;
        case O_DONE:
            return ps_fail(ps, "TRAILING_DATA");
        default:
            return ps_fail(ps, "INTERNAL");
        }
    }
    return 0;
}

static int run_parse(FILE *in_fp, ChunkSpec *cs, int show_stats, int bench_mode) {
    double t0 = now_sec();
    Parser ps;
    memset(&ps, 0, sizeof(ps));
    ps.outer = O_HDR;
    ps.mode = MODE_SSE;
    ps.bench = bench_mode;
    setvbuf(stdout, NULL, _IOFBF, 1 << 16);

    int rc = 0;
    for (;;) {
        if (ps.in_pos == ps.in_len) {
            ps.in_pos = 0;
            ps.in_len = 0;
            size_t want = next_chunk_len(cs);
            if (want > IO_BUF_SIZE) want = IO_BUF_SIZE;
            size_t got = fread(ps.in, 1, want, in_fp);
            ps.in_len = got;
            ps.total_read += got;
            if (got == 0) break;
        }
        if (parser_pump(&ps) < 0) { rc = 1; goto out; }
        if (ps.outer == O_DONE) {
            /*
             * Message complete.  If the buffer still holds bytes they are
             * illegal trailing data (reported by parser_pump's O_DONE
             * case).  Otherwise try one more refill: a non-zero read means
             * trailing data exists, a zero read means clean EOF.
             */
            if (ps.in_pos < ps.in_len) {
                ps_fail(&ps, "TRAILING_DATA");
                rc = 1;
                goto out;
            }
            ps.in_pos = 0;
            ps.in_len = 0;
            size_t got2 = fread(ps.in, 1, 1, in_fp);
            if (got2 != 0) {
                ps.in_len = got2;
                ps.total_read += got2;
                ps_fail(&ps, "TRAILING_DATA");
                rc = 1;
                goto out;
            }
            break;
        }
    }

    if (rc == 0) {
        if (ps.mode == MODE_BLOB) {
            ps_fail(&ps, "UNCLOSED_BLOB");
            rc = 1;
            goto out;
        }
        if (ps.outer != O_DONE) {
            ps_fail(&ps, "TRUNCATED_CHUNK");
            rc = 1;
            goto out;
        }
    }

    {
        double sec = now_sec() - t0;
        uint64_t rss = get_max_rss();
        if (show_stats || bench_mode) {
            double mb_s = sec > 0.0 ? ((double)ps.decoded / (1024.0 * 1024.0)) / sec : 0.0;
            FILE *out = bench_mode ? stdout : stderr;
            fprintf(out,
                    "{\"events\":%llu,\"blobs\":%llu,\"decoded_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f,\"max_rss\":%llu}\n",
                    (unsigned long long)ps.events,
                    (unsigned long long)ps.blobs,
                    (unsigned long long)ps.decoded,
                    sec, mb_s,
                    (unsigned long long)rss);
        }
    }

out:
    db_free(&ps.hdr);
    db_free(&ps.line);
    db_free(&ps.ev_name);
    db_free(&ps.ev_id);
    db_free(&ps.ev_data);
    return rc;
}

/* ================================== CLI ================================== */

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
        if (parse_chunk_spec("65536", &cs) != 0) { fclose(fp); return 1; }
        int rc = run_parse(fp, &cs, 1, 1);
        fclose(fp);
        remove(tmp);
        free(cs.flist);
        return rc;
    }

    ChunkSpec cs;
    if (parse_chunk_spec("4096", &cs) != 0) return 2;
    int stats = 0;
    const char *in_path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--chunk-spec") == 0) {
            if (i + 1 >= argc) { free(cs.flist); return 2; }
            free(cs.flist);
            if (parse_chunk_spec(argv[++i], &cs) != 0) return 2;
        } else if (strcmp(argv[i], "--stats") == 0) {
            stats = 1;
        } else if (argv[i][0] == '-') {
            free(cs.flist);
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

