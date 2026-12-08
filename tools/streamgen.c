/* 生成压测用的混合流：streamgen MB [TOOL_KB] > out */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t s = 88172645463325252ULL;
static unsigned rnd(unsigned n) {
    s ^= s << 13; s ^= s >> 7; s ^= s << 17;
    return (unsigned)(s % n);
}

static const char *TEXT[] = {
    "模型正在思考下一步该调用哪个工具。", "Plain progress text, nothing special here. ", "😀👍🏽 ",
    "a < b and c > d ", "<tool partial tag ", "</tool_call> appears in prose ", "Ünïcödé ", "\n",
    "<tool_call id=\"bad id\"> is not a real tag. ", "𝄞 music ",
};
static const char *STR[] = {
    "北京", "\\uD83D\\uDE00", "\\ud834\\udd1e", "\\\"quoted\\\"", "\\\\path\\\\", "<\\\\/tool_call>",
    "\\n\\t", "\\u00e9", "😀", "plain", "\\/", "<tool_call id=\\\"x\\\">", "Ω≈ç",
};

static size_t total;
static void out(const char *p) { size_t n = strlen(p); fwrite(p, 1, n, stdout); total += n; }

static size_t tool_body(int depth, size_t budget) {
    size_t before = total;
    out("{");
    int first = 1;
    while (total - before < budget) {
        if (!first) out(rnd(3) ? "," : " ,\n ");
        first = 0;
        char key[32];
        snprintf(key, sizeof key, "\"k%u\":", rnd(1000));
        out(key);
        unsigned r = rnd(10);
        if (r < 2 && depth < 12) {
            tool_body(depth + 1, budget / 8 + 16);
        } else if (r < 3) {
            out("[1, -2.5e3, true, null, false, \"x\"]");
        } else if (r < 4) {
            char num[32];
            snprintf(num, sizeof num, "%u", rnd(1000000));
            out(num);
        } else {
            out("\"");
            unsigned k = 1 + rnd(6);
            for (unsigned i = 0; i < k; i++) out(STR[rnd(sizeof STR / sizeof *STR)]);
            out("\"");
        }
    }
    out("}");
    return total - before;
}

int main(int argc, char **argv) {
    double mb = argc > 1 ? atof(argv[1]) : 32.0;
    size_t tool_kb = argc > 2 ? (size_t)atol(argv[2]) : 384;
    size_t target = (size_t)(mb * 1048576.0);
    unsigned id = 0;
    while (total < target) {
        unsigned k = 20 + rnd(200);
        for (unsigned i = 0; i < k; i++) out(TEXT[rnd(sizeof TEXT / sizeof *TEXT)]);
        char tag[64];
        snprintf(tag, sizeof tag, "<tool_call id=\"call_%u\">", id++);
        out(tag);
        out(" ");
        tool_body(0, tool_kb * 1024);
        out("\n</tool_call>");
    }
    return 0;
}
