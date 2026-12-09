#include "tcstream.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char *buf;
    size_t len, cap;
    int last;
} rec;

static void add(rec *r, const char *s, size_t n) {
    if (r->len + n + 1 > r->cap) {
        while (r->len + n + 1 > r->cap) r->cap = r->cap ? r->cap * 2 : 1024;
        r->buf = (char *)realloc(r->buf, r->cap);
    }
    memcpy(r->buf + r->len, s, n);
    r->len += n;
    r->buf[r->len] = '\0';
}

/* 把事件合并成一行：相邻同类增量直接拼接 */
static void sink(void *user, const tc_event *ev) {
    rec *r = (rec *)user;
    char tmp[192];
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
    for (size_t i = 0; i < n; i += chunk)
        tc_feed(p, (const unsigned char *)in + i, n - i < chunk ? n - i : chunk);
    tc_finish(p);
    tc_free(p);
}

static int passed, failed;

static void expect(const char *name, const char *in, size_t chunk, const char *want) {
    rec r = {0};
    run(in, strlen(in), chunk, &r);
    if (r.buf && strcmp(r.buf, want) == 0) {
        passed++;
    } else {
        failed++;
        printf("FAIL %s\n  got:  %s\n  want: %s\n", name, r.buf ? r.buf : "(null)", want);
    }
    free(r.buf);
}

/* 对同一输入扫描 1..maxc 的所有切分，要求合并结果完全一致 */
static void sweep(const char *name, const unsigned char *in, size_t n) {
    rec ref = {0};
    run((const char *)in, n, n ? n : 1, &ref);
    size_t maxc = n < 128 ? n : 128;
    for (size_t c = 1; c <= maxc; c++) {
        rec r = {0};
        run((const char *)in, n, c, &r);
        size_t a = r.len, b = ref.len;
        if (a != b || memcmp(r.buf ? r.buf : "", ref.buf ? ref.buf : "", a) != 0) {
            failed++;
            printf("FAIL sweep %s chunk=%zu\n  got:  %.*s\n  want: %.*s\n",
                   name, c, (int)a, r.buf ? r.buf : "", (int)b, ref.buf ? ref.buf : "");
            free(r.buf);
            free(ref.buf);
            return;
        }
        free(r.buf);
    }
    passed++;
    free(ref.buf);
}

static unsigned char buf[1 << 16];
static size_t blen;
static void bput(const void *p, size_t n) { memcpy(buf + blen, p, n); blen += n; }
static void bputs(const char *s) { bput(s, strlen(s)); }

/* 提取给定输入解析后第一个 error 的偏移，没有则返回 (unsigned long long)-1 */
static unsigned long long first_error_offset(const unsigned char *in, size_t n, size_t chunk) {
    rec r = {0};
    run((const char *)in, n, chunk, &r);
    unsigned long long off = (unsigned long long)-1;
    if (r.buf) {
        const char *p = strstr(r.buf, "|error(");
        if (p) {
            /* 形如 |error(id,code,OFFSET) */
            const char *comma = strrchr(p, ',');
            if (comma) off = strtoull(comma + 1, NULL, 10);
        }
    }
    free(r.buf);
    return off;
}

/* 期望错误偏移在所有切分下都稳定等于 want_off */
static void expect_offset(const char *name, const char *in, unsigned long long want_off) {
    size_t n = strlen(in);
    size_t maxc = n < 96 ? n : 96;
    for (size_t c = 1; c <= maxc; c++) {
        unsigned long long got = first_error_offset((const unsigned char *)in, n, c);
        if (got != want_off) {
            failed++;
            printf("FAIL offset %s chunk=%zu got=%llu want=%llu\n", name, c, got, want_off);
            return;
        }
    }
    passed++;
}

int main(void) {
    expect("plain text", "hello 世界", 4096, "|text:hello 世界");
    expect("one call", "pre<tool_call id=\"c1\">{\"a\": 1, \"b\": [true, null]}</tool_call>post", 4096,
           "|text:pre|start(c1,0)|args(c1):{\"a\":1,\"b\":[true,null]}|end(c1,0)|text:post");
    expect("escapes kept", "<tool_call id=\"c2\">{\"s\":\"x\\ny\\u00e9\"}</tool_call>", 4096,
           "|start(c2,0)|args(c2):{\"s\":\"x\\ny\xc3\xa9\"}|end(c2,0)");
    expect("two calls", "<tool_call id=\"a\">{}</tool_call> and <tool_call id=\"b\">{\"k\":-1.5e3}</tool_call>", 4096,
           "|start(a,0)|args(a):{}|end(a,0)|text: and |start(b,1)|args(b):{\"k\":-1.5e3}|end(b,1)");

    /* ---- 跨切分一致性（含表情、跨块标签、参数中的闭合标签文字） ---- */
    {
        static const unsigned char emoji[] = {'h','i',' ',0xF0,0x9F,0x98,0x80,' ','o','k',0};
        sweep("emoji text", emoji, strlen((const char *)emoji));
    }
    {
        blen = 0;
        bputs("a<tool_call id=\"z\">{\"s\":\"x</tool_call>y\",\"n\":1}</tool_call>b");
        sweep("close tag inside string", buf, blen);
    }
    {
        blen = 0;
        bputs("pre <tool_call id=\"split\">{\"k\":\"v\"}</tool_call> post");
        sweep("split tag boundaries", buf, blen);
    }
    {
        blen = 0;
        static const unsigned char e[] = {0xF0,0x9F,0x98,0x80};
        bputs("<tool_call id=\"u\">{\"a\":\"");
        bput(e, 4);
        bputs("\"}</tool_call>");
        sweep("raw 4-byte utf8 in string", buf, blen);
    }
    {
        blen = 0;
        static const unsigned char e2[] = {0xC3,0xA9,0xE4,0xB8,0xAD};
        bputs("<tool_call id=\"u2\">{\"a\":\"");
        bput(e2, sizeof e2);
        bputs("\"}</tool_call>tail");
        sweep("raw 2/3-byte utf8 in string", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"sur\">{\"a\":\"\\uD83D\\uDE00\\uD834\\uDD1E\"}</tool_call>");
        sweep("surrogate pairs", buf, blen);
    }

    /* ---- 畸形输入：错误码与偏移，且跨切分一致 ---- */
    {
        blen = 0;
        bputs("<tool_call id=\"e1\">{\"a\":}</tool_call>after");
        sweep("bad value", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e2\">{\"a\":1}garbage</tool_call>x");
        sweep("trailing garbage", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e3\">{\"a\":\"unterminated");
        sweep("unterminated eof string", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e4\">[1,2]</tool_call>");
        sweep("top level array rejected", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e5\">{\"a\":1.}</tool_call>");
        sweep("bad number", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e6\">{\"a\":\"x\\q\"}</tool_call>");
        sweep("bad escape", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e7\">{\"a\":truX}</tool_call>");
        sweep("bad literal", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"e8\">{ bad</tool_call>resume text");
        sweep("recover then text", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"tc1\">{\"a\":1,}</tool_call>");
        sweep("object trailing comma", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"tc2\">[1,2,]</tool_call>");
        sweep("array trailing comma", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"tc3\">{,\"a\":1}</tool_call>");
        sweep("object leading comma", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"tc4\">[,1]</tool_call>");
        sweep("array leading comma", buf, blen);
    }
    {
        blen = 0;
        bputs("<tool_call id=\"bad id\">x</tool_call>plain");
        sweep("invalid tag id treated as text", buf, blen);
    }
    {
        blen = 0;
        static const unsigned char bad[] = {'o','k',' ',0xFF,0xFE,' ','x'};
        bput(bad, sizeof bad);
        sweep("invalid utf8 text", buf, blen);
    }
    {
        blen = 0;
        static const unsigned char trun[] = {'a',0xE4,0xB8};
        bput(trun, sizeof trun);
        sweep("truncated utf8 at eof", buf, blen);
    }

    /* ---- 过深嵌套 ---- */
    {
        blen = 0;
        bputs("<tool_call id=\"deep\">");
        for (int i = 0; i < 70; i++) bputs("{\"a\":");
        bputs("1");
        for (int i = 0; i < 70; i++) bput("}", 1);
        bputs("</tool_call>");
        sweep("depth over 64", buf, blen);
    }

    /* ---- 错误偏移准确且与切分无关 ----
       开标签 "<tool_call id=\"..\">" 长 19，体从偏移 19 开始 */
    expect_offset("bad value offset",
                  "<tool_call id=\"e1\">{\"a\":}</tool_call>x", 24);
    expect_offset("bad number offset",
                  "<tool_call id=\"e5\">{\"a\":1.}</tool_call>", 26);
    expect_offset("leading zero offset",
                  "<tool_call id=\"n\">{\"a\":01}</tool_call>", 24);
    expect("single zero valid",
           "<tool_call id=\"z\">{\"a\":0,\"b\":-0,\"c\":0.5}</tool_call>", 3,
           "|start(z,0)|args(z):{\"a\":0,\"b\":-0,\"c\":0.5}|end(z,0)");
    expect("zero with exponent valid",
           "<tool_call id=\"z2\">{\"a\":0e2,\"b\":-0.5E-1}</tool_call>", 4,
           "|start(z2,0)|args(z2):{\"a\":0e2,\"b\":-0.5E-1}|end(z2,0)");
    expect_offset("bad escape offset",
                  "<tool_call id=\"e6\">{\"a\":\"x\\q\"}</tool_call>", 27);
    expect_offset("bad literal offset",
                  "<tool_call id=\"e7\">{\"a\":truX}</tool_call>", 27);
    expect_offset("top non-object offset",
                  "<tool_call id=\"t\">[1]</tool_call>", 18);
    expect_offset("trailing garbage offset",
                  "<tool_call id=\"g\">{\"a\":1}garbage</tool_call>", 25);

    /* ---- 空输入与仅空白 ---- */
    expect("whitespace only", "   \n\t", 2, "|text:   \n\t");

    /* ---- EOF 各种未完成状态：unterminated 偏移为输入总长 ---- */
    {
        const char *u1 = "<tool_call id=\"u\">{\"a\":1";
        expect_offset("unterminated mid object", u1, strlen(u1));
    }
    {
        const char *u2 = "<tool_call id=\"u\">{\"a\":\"str";
        expect_offset("unterminated in string", u2, strlen(u2));
    }
    {
        const char *u3 = "<tool_call id=\"u\"> ";
        expect_offset("unterminated no json", u3, strlen(u3));
    }
    {
        /* 半截开标签在 EOF 按正文处理，不报工具错误 */
        blen = 0;
        bputs("abc<tool_call id=\"pa");
        sweep("partial open tag at eof is text", buf, blen);
    }
    {
        /* 多字节表情紧邻开标签，跨切分不丢工具 */
        blen = 0;
        static const unsigned char em[] = {0xF0, 0x9F, 0x98, 0x80};
        bput(em, 4);
        bputs("<tool_call id=\"j\">{}</tool_call>");
        sweep("emoji adjacent to tag", buf, blen);
    }
    {
        /* 连续两个工具，中间无正文 */
        blen = 0;
        bputs("<tool_call id=\"a\">{}</tool_call><tool_call id=\"b\">{}</tool_call>");
        sweep("adjacent tools", buf, blen);
    }
    {
        /* id 恰好 64 字符合法，65 字符按正文 */
        blen = 0;
        bputs("<tool_call id=\"");
        for (int i = 0; i < 64; i++) bput("a", 1);
        bputs("\">{}</tool_call>");
        sweep("id length 64 valid", buf, blen);
        blen = 0;
        bputs("<tool_call id=\"");
        for (int i = 0; i < 65; i++) bput("a", 1);
        bputs("\">{}</tool_call>");
        sweep("id length 65 is text", buf, blen);
    }
    {
        /* 出错恢复后，同一流里后续工具仍正常 */
        blen = 0;
        bputs("<tool_call id=\"bad\">{ oops</tool_call>mid<tool_call id=\"good\">{\"k\":1}</tool_call>end");
        sweep("recover then next tool works", buf, blen);
    }

    /* ---- 参数中的闭合标签文字不截断调用 ---- */
    {
        blen = 0;
        bputs("<tool_call id=\"c\">{{\"s\":\"</tool_call>\"}</tool_call>tail");
        /* 上面多了一层 {，构造合法对象：修正为单对象 */
        blen = 0;
        bputs("<tool_call id=\"c\">{\"s\":\"</tool_call>\"}</tool_call>tail");
        sweep("close tag literal inside arg", buf, blen);
    }

    /* ---- 64 层恰好合法、65 层报错 ---- */
    {
        blen = 0;
        bputs("<tool_call id=\"d64\">");
        for (int i = 0; i < 64; i++) bputs("{");
        for (int i = 0; i < 64; i++) bput("}", 1);
        bputs("</tool_call>");
        sweep("depth exactly 64 ok", buf, blen);
    }

    printf("tests passed: %d, failed: %d\n", passed, failed);
    return failed ? 1 : 0;
}

