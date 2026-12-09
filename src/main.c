#include "tcstream.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define CHUNK_MAX 16777216L

typedef struct {
    int kind;          /* 0 固定, 1 随机, 2 列表文件 */
    long fixed;
    uint64_t rng;
    long rmax;
    FILE *list;
    long cap;
} chunk_spec;

typedef struct {
    long long events;
} sink_ctx;

#define OUT_BUF_CAP (1u << 16)   /* 输出批量缓冲上界：常驻内存有界 */
#define READ_BUF_CAP (1u << 16)  /* 流式读取缓冲上界 */

static char *ob;
static size_t ob_len, ob_cap;
static FILE *ob_file;

static void ob_flush(void) {
    if (ob_len) fwrite(ob, 1, ob_len, ob_file);
    ob_len = 0;
}

static void ob_put(const char *s, size_t n) {
    if (ob_len + n > OUT_BUF_CAP) {
        ob_flush();
        if (n > OUT_BUF_CAP) { fwrite(s, 1, n, ob_file); return; }
    }
    if (ob_len + n > ob_cap) {
        size_t cap = ob_cap ? ob_cap : 4096;
        while (cap < ob_len + n) cap *= 2;
        ob = (char *)realloc(ob, cap);
        ob_cap = cap;
    }
    memcpy(ob + ob_len, s, n);
    ob_len += n;
}

static void ob_str(const char *s) { ob_put(s, strlen(s)); }

static void put_json_str(const char *s, size_t n) {
    static const char hexd[] = "0123456789abcdef";
    ob_put("\"", 1);
    size_t run = 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c >= 0x20 && c != '"' && c != '\\') {
            run++;
            continue;
        }
        if (run) ob_put(s + i - run, run);
        run = 0;
        switch (c) {
        case '"': ob_put("\\\"", 2); break;
        case '\\': ob_put("\\\\", 2); break;
        case '\n': ob_put("\\n", 2); break;
        case '\r': ob_put("\\r", 2); break;
        case '\t': ob_put("\\t", 2); break;
        case '\b': ob_put("\\b", 2); break;
        case '\f': ob_put("\\f", 2); break;
        default: {
            char u[6] = {'\\', 'u', '0', '0', hexd[c >> 4], hexd[c & 15]};
            ob_put(u, 6);
        }
        }
    }
    if (run) ob_put(s + n - run, run);
    ob_put("\"", 1);
}

static void on_event(void *user, const tc_event *ev) {
    sink_ctx *c = (sink_ctx *)user;
    char num[64];
    c->events++;
    switch (ev->kind) {
    case TC_TEXT:
        ob_str("{\"type\":\"text_delta\",\"text\":");
        put_json_str(ev->data, ev->len);
        ob_str("}\n");
        break;
    case TC_START:
    case TC_END:
        ob_str(ev->kind == TC_START ? "{\"type\":\"tool_start\",\"id\":" : "{\"type\":\"tool_end\",\"id\":");
        put_json_str(ev->id, strlen(ev->id));
        snprintf(num, sizeof num, ",\"index\":%lld}\n", ev->index);
        ob_str(num);
        break;
    case TC_ARGS:
        ob_str("{\"type\":\"tool_arg_delta\",\"id\":");
        put_json_str(ev->id, strlen(ev->id));
        ob_str(",\"delta\":");
        put_json_str(ev->data, ev->len);
        ob_str("}\n");
        break;
    case TC_ERROR:
        ob_str("{\"type\":\"error\",\"id\":");
        put_json_str(ev->id, strlen(ev->id));
        ob_str(",\"code\":\"");
        ob_str(ev->code);
        snprintf(num, sizeof num, "\",\"offset\":%llu}\n", ev->offset);
        ob_str(num);
        break;
    }
}

static int parse_long(const char *s, long lo, long hi, long *out) {
    char *end;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (errno || end == s || *end != '\0' || v < lo || v > hi) return -1;
    *out = v;
    return 0;
}

static int spec_parse(chunk_spec *cs, const char *s) {
    memset(cs, 0, sizeof *cs);
    if (strncmp(s, "rand:", 5) == 0) {
        char buf[64];
        const char *colon = strchr(s + 5, ':');
        long seed;
        if (!colon || (size_t)(colon - (s + 5)) >= sizeof buf) return -1;
        memcpy(buf, s + 5, (size_t)(colon - (s + 5)));
        buf[colon - (s + 5)] = '\0';
        if (parse_long(buf, 0, 0x7fffffffL, &seed) || parse_long(colon + 1, 1, CHUNK_MAX, &cs->rmax)) return -1;
        cs->kind = 1;
        cs->rng = (uint64_t)seed * 0x9E3779B97F4A7C15ULL + 0x2545F4914F6CDD1DULL;
        cs->cap = cs->rmax;
        return 0;
    }
    if (strncmp(s, "file:", 5) == 0) {
        cs->kind = 2;
        cs->list = fopen(s + 5, "r");
        if (!cs->list) return -1;
        long v;
        int any = 0;
        while (fscanf(cs->list, "%ld", &v) == 1) {
            if (v < 1 || v > CHUNK_MAX) return -1;
            if (v > cs->cap) cs->cap = v;
            any = 1;
        }
        if (!any || !feof(cs->list)) return -1;
        rewind(cs->list);
        return 0;
    }
    if (parse_long(s, 1, CHUNK_MAX, &cs->fixed)) return -1;
    cs->cap = cs->fixed;
    return 0;
}

static long spec_next(chunk_spec *cs) {
    if (cs->kind == 0) return cs->fixed;
    if (cs->kind == 1) {
        cs->rng ^= cs->rng << 13;
        cs->rng ^= cs->rng >> 7;
        cs->rng ^= cs->rng << 17;
        return (long)(cs->rng % (uint64_t)cs->rmax) + 1;
    }
    long v;
    if (fscanf(cs->list, "%ld", &v) != 1) {
        rewind(cs->list);
        if (fscanf(cs->list, "%ld", &v) != 1) v = 1;
    }
    return v;
}

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}

static void usage(void) {
    fputs("usage: streamtc [--chunk-spec N|rand:SEED:MAX|file:PATH] [--stats] [INPUT]\n", stderr);
}

int main(int argc, char **argv) {
    const char *spec = "65536";
    const char *path = NULL;
    int stats = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--chunk-spec") == 0 && i + 1 < argc) spec = argv[++i];
        else if (strcmp(argv[i], "--stats") == 0) stats = 1;
        else if (argv[i][0] == '-' && argv[i][1] != '\0') { usage(); return 2; }
        else if (!path) path = argv[i];
        else { usage(); return 2; }
    }
    chunk_spec cs;
    if (spec_parse(&cs, spec)) {
        fprintf(stderr, "streamtc: invalid chunk spec: %s\n", spec);
        return 2;
    }
    FILE *in = stdin;
    if (path && strcmp(path, "-") != 0) {
        in = fopen(path, "rb");
        if (!in) {
            fprintf(stderr, "streamtc: cannot open %s: %s\n", path, strerror(errno));
            return 2;
        }
    }
    ob_file = stdout;
    sink_ctx ctx = {0};
    tc_parser *p = tc_new(on_event, &ctx);
    if (!p) { fputs("streamtc: out of memory\n", stderr); return 1; }
    /* 流式读取：按切分规格凑满一块即喂给解析器，绝不整体缓存输入。
       pend 仅需容纳单个块，容量按本规格最大块长分配。 */
    double t0 = now_ms();
    long long chunks = 0;
    size_t pend_cap = (size_t)cs.cap;
    if (pend_cap < READ_BUF_CAP) pend_cap = READ_BUF_CAP;
    unsigned char *rbuf = (unsigned char *)malloc(READ_BUF_CAP);
    unsigned char *pend = (unsigned char *)malloc(pend_cap);
    if (!rbuf || !pend) {
        free(rbuf); free(pend); tc_free(p);
        fputs("streamtc: out of memory\n", stderr);
        return 1;
    }
    size_t pend_len = 0;
    size_t want = (size_t)spec_next(&cs);
    size_t got;
    while ((got = fread(rbuf, 1, READ_BUF_CAP, in)) > 0) {
        size_t ri = 0;
        while (ri < got) {
            size_t take = want - pend_len;
            if (take > got - ri) take = got - ri;
            memcpy(pend + pend_len, rbuf + ri, take);
            pend_len += take;
            ri += take;
            if (pend_len == want) {
                tc_feed(p, pend, pend_len);
                pend_len = 0;
                chunks++;
                want = (size_t)spec_next(&cs);
            }
        }
    }
    if (pend_len) {
        tc_feed(p, pend, pend_len);
        chunks++;
    }
    tc_finish(p);
    ob_flush();
    fflush(stdout);
    double ms = now_ms() - t0;
    if (stats) {
        struct rusage ru;
        getrusage(RUSAGE_SELF, &ru);
        long rss_kib = ru.ru_maxrss;
#ifdef __APPLE__
        rss_kib /= 1024;
#endif
        double mb = tc_bytes(p) / 1048576.0;
        fprintf(stderr,
                "{\"bytes\":%llu,\"chunks\":%lld,\"events\":%lld,\"tools\":%lld,\"errors\":%lld,"
                "\"elapsed_ms\":%.1f,\"mb_per_s\":%.1f,\"peak_rss_kb\":%ld}\n",
                tc_bytes(p), chunks, ctx.events, tc_tools(p), tc_errors(p), ms,
                ms > 0 ? mb / (ms / 1000.0) : 0.0, rss_kib);
    }
    free(rbuf);
    free(pend);
    free(ob);
    tc_free(p);
    if (in != stdin) fclose(in);
    if (cs.list) fclose(cs.list);
    return 0;
}
