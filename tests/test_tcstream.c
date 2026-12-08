#include "tcstream.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char buf[8192];
    size_t len;
    int last;
} rec;

static void add(rec *r, const char *s, size_t n) {
    if (r->len + n >= sizeof r->buf) n = sizeof r->buf - r->len - 1;
    memcpy(r->buf + r->len, s, n);
    r->len += n;
    r->buf[r->len] = '\0';
}

/* 把事件合并成一行便于比较：相邻同类增量直接拼接 */
static void sink(void *user, const tc_event *ev) {
    rec *r = (rec *)user;
    char tmp[160];
    int cont = (ev->kind == TC_TEXT || ev->kind == TC_ARGS) && r->last == (int)ev->kind;
    if (!cont) {
        switch (ev->kind) {
        case TC_TEXT: add(r, "|text:", 6); break;
        case TC_ARGS: snprintf(tmp, sizeof tmp, "|args(%s):", ev->id); add(r, tmp, strlen(tmp)); break;
        case TC_START: snprintf(tmp, sizeof tmp, "|start(%s,%lld)", ev->id, ev->index); add(r, tmp, strlen(tmp)); break;
        case TC_END: snprintf(tmp, sizeof tmp, "|end(%s,%lld)", ev->id, ev->index); add(r, tmp, strlen(tmp)); break;
        case TC_ERROR: snprintf(tmp, sizeof tmp, "|error(%s,%s,%llu)", ev->id, ev->code, ev->offset); add(r, tmp, strlen(tmp)); break;
        }
    }
    if (ev->kind == TC_TEXT || ev->kind == TC_ARGS) add(r, ev->data, ev->len);
    r->last = (int)ev->kind;
}

static void run(const char *in, size_t n, size_t chunk, rec *r) {
    memset(r, 0, sizeof *r);
    r->last = -1;
    tc_parser *p = tc_new(sink, r);
    for (size_t i = 0; i < n; i += chunk) tc_feed(p, (const unsigned char *)in + i, n - i < chunk ? n - i : chunk);
    tc_finish(p);
    tc_free(p);
}

static int passed, failed;

static void expect(const char *name, const char *in, size_t chunk, const char *want) {
    rec r;
    run(in, strlen(in), chunk, &r);
    if (strcmp(r.buf, want) == 0) {
        passed++;
    } else {
        failed++;
        printf("FAIL %s\n  got:  %s\n  want: %s\n", name, r.buf, want);
    }
}

int main(void) {
    expect("plain text", "hello 世界", 4096, "|text:hello 世界");
    expect("one call", "pre<tool_call id=\"c1\">{\"a\": 1, \"b\": [true, null]}</tool_call>post", 4096,
           "|text:pre|start(c1,0)|args(c1):{\"a\":1,\"b\":[true,null]}|end(c1,0)|text:post");
    expect("escapes kept", "<tool_call id=\"c2\">{\"s\":\"x\\ny\\u00e9\"}</tool_call>", 4096,
           "|start(c2,0)|args(c2):{\"s\":\"x\\ny\xc3\xa9\"}|end(c2,0)");
    expect("two calls", "<tool_call id=\"a\">{}</tool_call> and <tool_call id=\"b\">{\"k\":-1.5e3}</tool_call>", 4096,
           "|start(a,0)|args(a):{}|end(a,0)|text: and |start(b,1)|args(b):{\"k\":-1.5e3}|end(b,1)");
    printf("tests passed: %d, failed: %d\n", passed, failed);
    return failed ? 1 : 0;
}
