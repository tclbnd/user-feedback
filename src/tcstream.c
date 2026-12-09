#include "tcstream.h"

#include <stdlib.h>
#include <string.h>

static const char OPEN_TAG[] = "<tool_call id=\"";
#define OPEN_LEN 15
static const char CLOSE_TAG[] = "</tool_call>";
#define CLOSE_LEN 12

typedef struct {
    char *p;
    size_t len, cap;
} sbuf;

static void sb_put(sbuf *b, const void *s, size_t n) {
    if (b->len + n > b->cap) {
        size_t cap = b->cap ? b->cap : 4096;
        while (cap < b->len + n) cap *= 2;
        b->p = (char *)realloc(b->p, cap);
        b->cap = cap;
    }
    memcpy(b->p + b->len, s, n);
    b->len += n;
}

struct tc_parser {
    tc_sink sink;
    void *user;
    sbuf acc;          /* 已收到的全部输入 */
    size_t pos;        /* 已处理到的位置 */
    int in_tool;
    size_t body;       /* 工具调用体起点 */
    char id[80];
    long long tools, errors;
};

static void emit(tc_parser *p, tc_kind kind, const char *data, size_t len, const char *code, unsigned long long off) {
    tc_event ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = kind;
    ev.id = kind == TC_TEXT ? NULL : p->id;
    ev.data = data;
    ev.len = len;
    ev.index = p->tools - 1;
    ev.code = code;
    ev.offset = off;
    p->sink(p->user, &ev);
}

/* 文本：非法字节替换为 U+FFFD */
static void emit_text(tc_parser *p, const unsigned char *s, size_t n) {
    if (!n) return;
    sbuf o = {0};
    size_t i = 0;
    while (i < n) {
        unsigned c = s[i];
        size_t k = 0;
        if (c < 0x80) k = 1;
        else if ((c & 0xE0) == 0xC0) k = 2;
        else if ((c & 0xF0) == 0xE0) k = 3;
        else if ((c & 0xF8) == 0xF0) k = 4;
        int ok = k > 0 && i + k <= n;
        for (size_t j = 1; ok && j < k; j++)
            if ((s[i + j] & 0xC0) != 0x80) ok = 0;
        if (ok) {
            sb_put(&o, s + i, k);
            i += k;
        } else {
            sb_put(&o, "\xEF\xBF\xBD", 3);
            i++;
        }
    }
    emit(p, TC_TEXT, o.p, o.len, NULL, 0);
    free(o.p);
}

/* ---------- 递归下降解析调用体 ---------- */

typedef struct {
    const unsigned char *s;
    size_t n, i;
    sbuf out;
} jp;

static void skip_ws(jp *j) {
    while (j->i < j->n && (j->s[j->i] == ' ' || j->s[j->i] == '\t' || j->s[j->i] == '\n' || j->s[j->i] == '\r')) j->i++;
}

static int hexv(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void put_utf8(sbuf *o, unsigned cp) {
    char b[4];
    if (cp < 0x80) { b[0] = (char)cp; sb_put(o, b, 1); }
    else if (cp < 0x800) { b[0] = (char)(0xC0 | (cp >> 6)); b[1] = (char)(0x80 | (cp & 0x3F)); sb_put(o, b, 2); }
    else { b[0] = (char)(0xE0 | (cp >> 12)); b[1] = (char)(0x80 | ((cp >> 6) & 0x3F)); b[2] = (char)(0x80 | (cp & 0x3F)); sb_put(o, b, 3); }
}

static int parse_string(jp *j) {
    sb_put(&j->out, "\"", 1);
    j->i++;
    while (j->i < j->n) {
        unsigned c = j->s[j->i];
        if (c == '"') { sb_put(&j->out, "\"", 1); j->i++; return 0; }
        if (c < 0x20) return -1;
        if (c != '\\') { sb_put(&j->out, &j->s[j->i], 1); j->i++; continue; }
        if (j->i + 1 >= j->n) return -1;
        c = j->s[j->i + 1];
        j->i += 2;
        switch (c) {
        case '"': sb_put(&j->out, "\\\"", 2); break;
        case '\\': sb_put(&j->out, "\\\\", 2); break;
        case '/': sb_put(&j->out, "/", 1); break;
        case 'b': sb_put(&j->out, "\\b", 2); break;
        case 'f': sb_put(&j->out, "\\f", 2); break;
        case 'n': sb_put(&j->out, "\\n", 2); break;
        case 'r': sb_put(&j->out, "\\r", 2); break;
        case 't': sb_put(&j->out, "\\t", 2); break;
        case 'u': {
            unsigned cp = 0;
            for (int k = 0; k < 4; k++) {
                int h = j->i < j->n ? hexv(j->s[j->i]) : -1;
                if (h < 0) return -1;
                cp = cp * 16 + (unsigned)h;
                j->i++;
            }
            if (cp < 0x20) {
                static const char hexd[] = "0123456789abcdef";
                char u[6] = {'\\', 'u', '0', '0', hexd[cp >> 4], hexd[cp & 15]};
                sb_put(&j->out, u, 6);
            } else if (cp == '"' || cp == '\\') {
                char e[2] = {'\\', (char)cp};
                sb_put(&j->out, e, 2);
            } else {
                put_utf8(&j->out, cp);
            }
            break;
        }
        default:
            j->i--;
            return -1;
        }
    }
    return -1;
}

static int parse_value(jp *j);

static int parse_container(jp *j, char open, char close) {
    sb_put(&j->out, &open, 1);
    j->i++;
    skip_ws(j);
    if (j->i < j->n && j->s[j->i] == (unsigned char)close) {
        sb_put(&j->out, &close, 1);
        j->i++;
        return 0;
    }
    for (;;) {
        skip_ws(j);
        if (open == '{') {
            if (j->i >= j->n || j->s[j->i] != '"' || parse_string(j)) return -1;
            skip_ws(j);
            if (j->i >= j->n || j->s[j->i] != ':') return -1;
            sb_put(&j->out, ":", 1);
            j->i++;
        }
        if (parse_value(j)) return -1;
        skip_ws(j);
        if (j->i >= j->n) return -1;
        if (j->s[j->i] == ',') { sb_put(&j->out, ",", 1); j->i++; continue; }
        if (j->s[j->i] == (unsigned char)close) { sb_put(&j->out, &close, 1); j->i++; return 0; }
        return -1;
    }
}

static int parse_value(jp *j) {
    skip_ws(j);
    if (j->i >= j->n) return -1;
    unsigned c = j->s[j->i];
    if (c == '{') return parse_container(j, '{', '}');
    if (c == '[') return parse_container(j, '[', ']');
    if (c == '"') return parse_string(j);
    static const char *lits[] = {"true", "false", "null"};
    for (int k = 0; k < 3; k++) {
        size_t L = strlen(lits[k]);
        if (j->i + L <= j->n && memcmp(j->s + j->i, lits[k], L) == 0) {
            sb_put(&j->out, lits[k], L);
            j->i += L;
            return 0;
        }
    }
    size_t st = j->i;
    while (j->i < j->n && strchr("+-0123456789.eE", j->s[j->i])) j->i++;
    if (j->i == st) return -1;
    sb_put(&j->out, j->s + st, j->i - st);
    return 0;
}

static void finish_tool(tc_parser *p, size_t close_at) {
    jp j = {(const unsigned char *)p->acc.p + p->body, close_at - p->body, 0, {0}};
    skip_ws(&j);
    int bad = j.i >= j.n || j.s[j.i] != '{' || parse_value(&j);
    if (!bad) {
        skip_ws(&j);
        bad = j.i != j.n;
    }
    if (j.out.len) emit(p, TC_ARGS, j.out.p, j.out.len, NULL, 0);
    if (bad) {
        p->errors++;
        emit(p, TC_ERROR, NULL, 0, "bad_json", p->body + j.i);
    } else {
        emit(p, TC_END, NULL, 0, NULL, 0);
    }
    free(j.out.p);
}

static void process(tc_parser *p) {
    for (;;) {
        const char *base = p->acc.p;
        size_t len = p->acc.len;
        if (p->in_tool) {
            size_t c = p->body;
            size_t found = (size_t)-1;
            while (c + CLOSE_LEN <= len) {
                if (memcmp(base + c, CLOSE_TAG, CLOSE_LEN) == 0) { found = c; break; }
                c++;
            }
            if (found == (size_t)-1) return;
            finish_tool(p, found);
            p->pos = found + CLOSE_LEN;
            p->in_tool = 0;
            continue;
        }
        size_t f = p->pos;
        size_t hit = (size_t)-1;
        while (f + OPEN_LEN <= len) {
            if (memcmp(base + f, OPEN_TAG, OPEN_LEN) == 0) { hit = f; break; }
            f++;
        }
        if (hit == (size_t)-1) {
            emit_text(p, (const unsigned char *)base + p->pos, len - p->pos);
            p->pos = len;
            return;
        }
        const char *q = memchr(base + hit + OPEN_LEN, '"', len - hit - OPEN_LEN);
        if (!q || (size_t)(q - base) + 1 >= len) {
            emit_text(p, (const unsigned char *)base + p->pos, hit - p->pos);
            p->pos = hit;
            return;
        }
        size_t idlen = (size_t)(q - (base + hit + OPEN_LEN));
        if (idlen == 0 || idlen > 64 || q[1] != '>') {
            emit_text(p, (const unsigned char *)base + p->pos, hit + 1 - p->pos);
            p->pos = hit + 1;
            continue;
        }
        emit_text(p, (const unsigned char *)base + p->pos, hit - p->pos);
        memcpy(p->id, base + hit + OPEN_LEN, idlen);
        p->id[idlen] = '\0';
        p->tools++;
        emit(p, TC_START, NULL, 0, NULL, 0);
        p->in_tool = 1;
        p->body = (size_t)(q - base) + 2;
        p->pos = p->body;
    }
}

tc_parser *tc_new(tc_sink sink, void *user) {
    tc_parser *p = (tc_parser *)calloc(1, sizeof *p);
    if (!p) return NULL;
    p->sink = sink;
    p->user = user;
    return p;
}

void tc_feed(tc_parser *p, const unsigned char *buf, size_t n) {
    sb_put(&p->acc, buf, n);
    process(p);
}

void tc_finish(tc_parser *p) {
    if (p->in_tool) {
        p->errors++;
        emit(p, TC_ERROR, NULL, 0, "unterminated", p->acc.len);
    } else if (p->pos < p->acc.len) {
        emit_text(p, (const unsigned char *)p->acc.p + p->pos, p->acc.len - p->pos);
    }
}

void tc_free(tc_parser *p) {
    free(p->acc.p);
    free(p);
}

unsigned long long tc_bytes(const tc_parser *p) { return p->acc.len; }
long long tc_tools(const tc_parser *p) { return p->tools; }
long long tc_errors(const tc_parser *p) { return p->errors; }
