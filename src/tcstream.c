#include "tcstream.h"

#include <stdlib.h>
#include <string.h>

/*
 * 增量流式解析器（有界内存）。
 *
 *  - 不保存历史输入：所有判定由显式状态机推进，常驻内存与输入长度无关。
 *  - 跨 feed 只保留尚未定案的少量字节（半截开标签 / 半截多字节序列），
 *    因而任意切分下事件序列（相邻同类增量拼接后）逐字节相同。
 *  - 工具体由 JSON 状态机边解析边以紧凑形式增量输出；字符串内部出现
 *    闭合标签不会被当作调用结束。
 *  - 错误偏移记录第一个使调用体不可能再合法的全局字节偏移，与分段无关。
 *
 * 处理函数返回本次消费的字节数；模式切换点会把剩余字节就地继续派发，
 * 因此 tc_feed 一次调用即可处理完整区间，total 始终等于已消费字节数。
 */

#define OPEN_TAG "<tool_call id=\""
#define OPEN_LEN 15
#define CLOSE_TAG "</tool_call>"
#define CLOSE_LEN 12
#define ID_MAX 64
#define MAX_DEPTH 64
#define OUT_CAP (1u << 16)
#define ID_SZ (ID_MAX + 1)

typedef struct { char *p; size_t len, cap; } sbuf;

static void sb_init(sbuf *b) { b->p = NULL; b->len = b->cap = 0; }

static int sb_reserve(sbuf *b, size_t n) {
    if (b->len + n <= b->cap) return 0;
    size_t cap = b->cap ? b->cap : 256;
    while (cap < b->len + n) cap *= 2;
    char *q = (char *)realloc(b->p, cap);
    if (!q) return -1;
    b->p = q; b->cap = cap;
    return 0;
}
static int sb_put(sbuf *b, const void *s, size_t n) {
    if (sb_reserve(b, n)) return -1;
    memcpy(b->p + b->len, s, n); b->len += n; return 0;
}
static int sb_putc(sbuf *b, char c) { return sb_put(b, &c, 1); }

enum { M_TEXT, M_TOOL, M_RECOVER };
enum { T_NORMAL, T_TAG_PREFIX, T_TAG_ID, T_TAG_GT };

enum {
    J_VALUE, J_OBJECT, J_ARRAY, J_COLON, J_AFTER,
    J_OBJ_NEED,     /* 对象内逗号之后，必须来一个 key */
    J_ARR_NEED,     /* 数组内逗号之后，必须来一个值 */
    J_STRING, J_KEYSTR, J_ESCAPE, J_UHEX, J_SURR,
    J_NUMBER, J_LITERAL, J_CLOSESCAN
};
enum { ST_OBJECT, ST_ARRAY };

struct tc_parser {
    tc_sink sink;
    void *user;
    int mode;
    unsigned long long total;

    /* 正文 */
    int tstate;
    size_t tmatch;
    sbuf ret;
    int u8_remain, u8_min2, u8_bad, u8_len1, u8_seen1;

    /* 工具 */
    char id[ID_SZ];
    size_t idlen;
    long long tools, errors;

    /* JSON */
    int jstate;
    int stack_kind[MAX_DEPTH];
    int depth;
    int num_stage;
    int lit_kind, lit_pos;
    int hex_count;
    unsigned hex_val, high_surr;
    int u8_rem_j, u8_min_j, u8_bad_j, u8_len_j, u8_seen_j;
    unsigned char u8_lead_j;   /* 当前字符串内多字节序列的首字节 */
    size_t close_match;

    sbuf text_out, arg_out;
};

/* ---------------- UTF-8 基础 ---------------- */

static int u8_len_of(unsigned char c) {
    if (c < 0x80) return 1;
    if (c >= 0xC2 && c <= 0xDF) return 2;
    if (c >= 0xE0 && c <= 0xEF) return 3;
    if (c >= 0xF0 && c <= 0xF4) return 4;
    return 0;
}
static int u8_min_second(unsigned char lead) {
    /* E0: A0..BF；F0: 90..BF；ED/F4: 80..8F；其余: 80..BF */
    if (lead == 0xE0) return 0xA0;
    if (lead == 0xF0) return 0x90;
    return 0x80;
}
static int u8_max_second(unsigned char lead) {
    /* ED/F4 的第二字节不得超过 0x8F（避免代理项与超范围码点） */
    if (lead == 0xED || lead == 0xF4) return 0x8F;
    return 0xBF;
}
static int is_cont(unsigned char c) { return (c & 0xC0) == 0x80; }

static void put_utf8(sbuf *o, unsigned cp) {
    if (cp < 0x80) {
        sb_putc(o, (char)cp);
    } else if (cp < 0x800) {
        sb_putc(o, (char)(0xC0 | (cp >> 6)));
        sb_putc(o, (char)(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        sb_putc(o, (char)(0xE0 | (cp >> 12)));
        sb_putc(o, (char)(0x80 | ((cp >> 6) & 0x3F)));
        sb_putc(o, (char)(0x80 | (cp & 0x3F)));
    } else {
        sb_putc(o, (char)(0xF0 | (cp >> 18)));
        sb_putc(o, (char)(0x80 | ((cp >> 12) & 0x3F)));
        sb_putc(o, (char)(0x80 | ((cp >> 6) & 0x3F)));
        sb_putc(o, (char)(0x80 | (cp & 0x3F)));
    }
}
static int hexv(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}
static int is_ws(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}
static int id_char(unsigned char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
           (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-';
}

/* ---------------- 事件 ---------------- */

static void emit(tc_parser *p, tc_kind kind, const char *data, size_t len,
                 const char *code, unsigned long long off) {
    tc_event ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = kind;
    ev.id = (kind == TC_TEXT) ? NULL : p->id;
    ev.data = data; ev.len = len;
    ev.index = p->tools - 1;
    ev.code = code; ev.offset = off;
    p->sink(p->user, &ev);
}
static void flush_text(tc_parser *p) {
    if (p->text_out.len) {
        emit(p, TC_TEXT, p->text_out.p, p->text_out.len, NULL, 0);
        p->text_out.len = 0;
    }
}
static void flush_args(tc_parser *p) {
    if (p->arg_out.len) {
        emit(p, TC_ARGS, p->arg_out.p, p->arg_out.len, NULL, 0);
        p->arg_out.len = 0;
    }
}
static void text_fffd(tc_parser *p) {
    static const unsigned char rep[3] = {0xEF, 0xBF, 0xBD};
    if (p->text_out.len + 3 > OUT_CAP) flush_text(p);
    sb_put(&p->text_out, rep, 3);
}
static inline void text_byte(tc_parser *p, unsigned char c) {
    if (p->text_out.len >= OUT_CAP) flush_text(p);
    p->text_out.p[p->text_out.len++] = (char)c;
}
static inline void arg_byte(tc_parser *p, char c) {
    if (p->arg_out.len >= OUT_CAP) flush_args(p);
    p->arg_out.p[p->arg_out.len++] = c;
}
static void arg_bytes(tc_parser *p, const char *s, size_t n) {
    for (size_t i = 0; i < n; i++) arg_byte(p, s[i]);
}

static void tool_error(tc_parser *p, const char *code, unsigned long long off) {
    flush_args(p);
    p->errors++;
    emit(p, TC_ERROR, NULL, 0, code, off);
    p->mode = M_RECOVER;
    p->close_match = 0;
    p->jstate = J_VALUE;
    p->depth = 0;
    p->u8_rem_j = 0;
    p->high_surr = 0;
}

/* ================================================================
 * 正文模式
 * ================================================================ */

/* 把 ret 中已确定为正文的字节按最大非法子序列规则输出 */
static void text_drain_ret(tc_parser *p) {
    const unsigned char *s = (const unsigned char *)p->ret.p;
    size_t n = p->ret.len, i = 0;
    while (i < n) {
        unsigned char c = s[i];
        int k = u8_len_of(c);
        if (k == 1) {
            text_byte(p, c);
            i++;
        } else if (k == 0) {
            text_fffd(p);             /* 非法首字节：一个 FFFD */
            i++;
        } else if (i + (size_t)k > n) {
            text_fffd(p);             /* 截断序列整体一个 FFFD */
            i = n;
        } else {
            int struct_ok = 1;
            for (int j = 1; j < k; j++)
                if (!is_cont(s[i + j])) { struct_ok = 0; break; }
            int codepoint_ok = struct_ok &&
                s[i + 1] >= (unsigned char)u8_min_second(c) &&
                s[i + 1] <= (unsigned char)u8_max_second(c);
            if (!struct_ok) {
                /* 续字节非法：与 Python 一致，逐字节 FFFD */
                for (int j = 0; j < k; j++) text_fffd(p);
            } else if (!codepoint_ok) {
                /* 结构完整但码点非法：同样逐字节 FFFD */
                for (int j = 0; j < k; j++) text_fffd(p);
            } else {
                for (int j = 0; j < k; j++) text_byte(p, s[i + j]);
            }
            i += (size_t)k;
        }
    }
}

static void reject_tag(tc_parser *p) {
    text_drain_ret(p);
    p->ret.len = 0;
    p->tstate = T_NORMAL;
    p->u8_remain = 0;
}

/*
 * 处理一个正文字节。
 * 返回 0：正常消费；1：已接受完整开标签、切到工具模式；
 * 返回 2：当前字节未消费（标签失配或多字节断裂后需重放）。
 */
static int text_byte_step(tc_parser *p, unsigned char c) {
    if (p->tstate == T_TAG_ID) {
        if (id_char(c)) {
            if (p->idlen < ID_MAX) p->id[p->idlen++] = (char)c;
            return 0;
        }
        if (c == '"') {
            if (p->idlen >= 1 && p->idlen <= ID_MAX) p->tstate = T_TAG_GT;
            else reject_tag(p);
            return 0;
        }
        reject_tag(p);
        return 2;
    }

    if (p->tstate == T_TAG_GT) {
        if (c == '>' && p->idlen >= 1 && p->idlen <= ID_MAX) {
            p->id[p->idlen] = '\0';
            p->ret.len = 0;
            flush_text(p);
            p->tools++;
            emit(p, TC_START, NULL, 0, NULL, 0);
            p->mode = M_TOOL;
            p->jstate = J_VALUE;
            p->depth = 0; p->num_stage = 0;
            p->high_surr = 0; p->u8_rem_j = 0;
            return 1;
        }
        reject_tag(p);
        return 2;
    }

    if (p->tstate == T_TAG_PREFIX) {
        if (c == (unsigned char)OPEN_TAG[p->tmatch]) {
            sb_putc(&p->ret, (char)c);
            p->tmatch++;
            if (p->tmatch == OPEN_LEN) { p->tstate = T_TAG_ID; p->idlen = 0; }
            return 0;
        }
        reject_tag(p);
        return 2;
    }

    /* T_NORMAL */
    if (c == '<') {
        sb_reserve(&p->ret, 1);
        sb_putc(&p->ret, (char)c);
        p->tstate = T_TAG_PREFIX;
        p->tmatch = 1;
        return 0;
    }
    if (c < 0x80) {
        text_byte(p, c);
        return 0;
    }

    if (p->u8_remain == 0) {
        int k = u8_len_of(c);
        if (k == 0) { text_fffd(p); return 0; }   /* 非法首字节：一个 FFFD */
        sb_reserve(&p->ret, (size_t)k);
        sb_putc(&p->ret, (char)c);
        p->u8_remain = k - 1;
        p->u8_min2 = u8_min_second(c);
        p->u8_len1 = k;
        p->u8_seen1 = 0;
        p->u8_bad = 0;
        return 0;
    }

    /* 多字节序列的续字节 */
    if (!is_cont(c)) {
        /* 断裂：已收到的字节形成截断序列，Python 对整个截断只给一个 FFFD */
        text_fffd(p);
        p->ret.len = 0;
        p->u8_remain = 0;
        return 2;                   /* 重放当前字节 */
    }
    sb_putc(&p->ret, (char)c);
    /* 第二字节范围非法（overlong/代理/超范围）记为结构非法 */
    if (p->u8_seen1 == 0) {
        unsigned char lead = (unsigned char)p->ret.p[0];
        if (c < (unsigned char)u8_min_second(lead) ||
            c > (unsigned char)u8_max_second(lead)) p->u8_bad = 1;
    }
    p->u8_seen1++;
    p->u8_remain--;
    if (p->u8_remain == 0) {
        size_t klen = p->ret.len;
        const unsigned char *seq = (const unsigned char *)p->ret.p;
        if (p->u8_bad) {
            /* 结构完整但非法：与 Python 一致，逐字节一个 FFFD */
            for (size_t j = 0; j < klen; j++) text_fffd(p);
        } else {
            for (size_t j = 0; j < klen; j++) text_byte(p, seq[j]);
        }
        p->ret.len = 0;
    }
    return 0;
}

/* 正文喂入；切到工具模式时返回已消费字节数，否则消费全部 */
static size_t text_feed(tc_parser *p, const unsigned char *buf, size_t n) {
    size_t i = 0;
    while (i < n) {
        /* 普通正文状态下的 ASCII 快速路径：连续可直接输出的字节一次搬走 */
        if (p->tstate == T_NORMAL && p->u8_remain == 0) {
            size_t j = i;
            while (j < n && buf[j] < 0x80 && buf[j] != '<') j++;
            if (j > i) {
                size_t run = j - i;
                for (size_t k = 0; k < run; k++) text_byte(p, buf[i + k]);
                i = j;
                if (i == n) break;
            }
        }
        int r = text_byte_step(p, buf[i]);
        if (r == 1) { p->total += i + 1; return i + 1; }
        if (r == 2) continue;       /* 重放当前字节 */
        i++;
    }
    p->total += n;
    return n;
}

/* ================================================================
 * JSON / 工具模式
 * ================================================================ */

static void j_emit_cp(tc_parser *p, unsigned cp) {
    if (cp < 0x20) {
        static const char hexd[] = "0123456789abcdef";
        char u[6] = {'\\', 'u', '0', '0', hexd[cp >> 4], hexd[cp & 15]};
        arg_bytes(p, u, 6);
    } else if (cp == '"' || cp == '\\') {
        arg_byte(p, '\\');
        arg_byte(p, (char)cp);
    } else {
        put_utf8(&p->arg_out, cp);
    }
}

static void after_value(tc_parser *p) {
    if (p->depth == 0) {
        p->jstate = J_CLOSESCAN;
        p->close_match = 0;
    } else {
        p->jstate = J_AFTER;
    }
}

static int begin_value(tc_parser *p, unsigned char c, unsigned long long off) {
    if (c == '{') {
        if (p->depth >= MAX_DEPTH) { tool_error(p, "too_deep", off); return -1; }
        p->stack_kind[p->depth++] = ST_OBJECT;
        arg_byte(p, '{');
        p->jstate = J_OBJECT;
        return 0;
    }
    if (c == '[') {
        if (p->depth >= MAX_DEPTH) { tool_error(p, "too_deep", off); return -1; }
        p->stack_kind[p->depth++] = ST_ARRAY;
        arg_byte(p, '[');
        p->jstate = J_ARRAY;
        return 0;
    }
    if (c == '"') {
        arg_byte(p, '"');
        p->u8_rem_j = 0;
        p->high_surr = 0;
        p->jstate = J_STRING;
        return 0;
    }
    if (c == 't' || c == 'f' || c == 'n') {
        p->lit_kind = (c == 't') ? 0 : (c == 'f') ? 1 : 2;
        p->lit_pos = 1;
        arg_byte(p, (char)c);
        p->jstate = J_LITERAL;
        return 0;
    }
    if (c == '-' || (c >= '0' && c <= '9')) {
        arg_byte(p, (char)c);
        /* num_stage: 0 负号后 1 多位整数 2 小数中 3 指数符号后 4 指数数字 5 单零 */
        if (c == '-') p->num_stage = 0;
        else if (c == '0') p->num_stage = 5;
        else p->num_stage = 1;
        p->jstate = J_NUMBER;
        return 0;
    }
    tool_error(p, "bad_json", off);
    return -1;
}

/* 数字推进：0 继续，1 合法结束（当前字节不属数字，需重放），-1 非法 */
static int number_step(tc_parser *p, unsigned char c) {
    int st = p->num_stage;
    if (c >= '0' && c <= '9') {
        if (st == 0) { p->num_stage = (c == '0') ? 5 : 1; return 0; }
        if (st == 3) { p->num_stage = 4; return 0; }
        if (st == 5) return -1;              /* 前导零后不得再跟数字 */
        if (st == 2) { p->num_stage = 1; return 0; }  /* 小数首位后进入数字中 */
        return 0;                            /* 阶段 1/4 继续数字 */
    }
    if (c == '.') {
        if (st == 1 || st == 5) { p->num_stage = 2; return 0; }
        return -1;
    }
    if (c == 'e' || c == 'E') {
        if (st == 1 || st == 2 || st == 5) { p->num_stage = 3; return 0; }
        return -1;
    }
    if (c == '+' || c == '-') {
        if (st == 3) { p->num_stage = 4; return 0; }
        return -1;
    }
    /* 终结态：1 多位整数 4 指数数字 5 单零；0/2/3 为悬空非法 */
    if (st == 0 || st == 2 || st == 3) return -1;
    return 1;
}

/* 字符串内原始字节；返回 -1 表示已报错并切到恢复模式 */
static int raw_string_byte(tc_parser *p, unsigned char c, unsigned long long off) {
    int is_key = (p->jstate == J_KEYSTR);
    if (c == '"') {
        arg_byte(p, '"');
        if (is_key) p->jstate = J_COLON;
        else if (p->depth == 0) { tool_error(p, "bad_json", off); return -1; }
        else p->jstate = J_AFTER;
        p->u8_rem_j = 0;
        return 0;
    }
    if (c < 0x20) { tool_error(p, "bad_json", off); return -1; }
    if (c == '\\') {
        p->lit_pos = is_key ? 1 : 0;   /* 记住转义结束后回到 key 还是 value */
        p->jstate = J_ESCAPE;
        return 0;
    }
    if (p->u8_rem_j == 0) {
        int k = u8_len_of(c);
        if (k == 0) { tool_error(p, "bad_json", off); return -1; }
        if (k == 1) { arg_byte(p, (char)c); return 0; }
        p->u8_rem_j = k - 1;
        p->u8_min_j = u8_min_second(c);
        p->u8_len_j = k;
        p->u8_lead_j = c;
        p->u8_seen_j = 0;
        p->u8_bad_j = 0;
        arg_byte(p, (char)c);
        return 0;
    }
    if (!is_cont(c)) { tool_error(p, "bad_json", off); return -1; }
    /* 第一个续字节（seen==0）即第二字节，适用 E0/F0/ED/F4 的特殊范围 */
    if (p->u8_seen_j == 0) {
        unsigned char lead = p->u8_lead_j;
        if (c < (unsigned char)u8_min_second(lead) ||
            c > (unsigned char)u8_max_second(lead)) p->u8_bad_j = 1;
    }
    p->u8_seen_j++;
    arg_byte(p, (char)c);
    p->u8_rem_j--;
    if (p->u8_rem_j == 0 && p->u8_bad_j) {
        tool_error(p, "bad_json", off);
        return -1;
    }
    return 0;
}

/* 工具喂入；返回消费字节数。出错切恢复、闭合后切正文时，剩余部分就地续派 */
static size_t tool_feed(tc_parser *p, const unsigned char *buf, size_t n) {
    size_t idx = 0;
    while (idx < n) {
        unsigned char c = buf[idx];
        unsigned long long off = p->total + idx;

        switch (p->jstate) {
        case J_VALUE:
            if (is_ws(c)) break;
            if (p->depth == 0 && c != '{') { tool_error(p, "bad_json", off); break; }
            begin_value(p, c, off);
            break;

        case J_OBJECT:
            if (is_ws(c)) break;
            if (c == '}') {
                arg_byte(p, '}');
                p->depth--;
                after_value(p);
                break;
            }
            if (c != '"') { tool_error(p, "bad_json", off); break; }
            arg_byte(p, '"');
            p->u8_rem_j = 0;
            p->high_surr = 0;
            p->jstate = J_KEYSTR;
            break;

        case J_ARRAY:
            if (is_ws(c)) break;
            if (c == ']') {
                arg_byte(p, ']');
                p->depth--;
                after_value(p);
                break;
            }
            if (c == ',') { tool_error(p, "bad_json", off); break; }
            begin_value(p, c, off);
            break;

        case J_COLON:
            if (is_ws(c)) break;
            if (c != ':') { tool_error(p, "bad_json", off); break; }
            arg_byte(p, ':');
            p->jstate = J_VALUE;
            break;

        case J_AFTER: {
            if (is_ws(c)) break;
            int kind = p->stack_kind[p->depth - 1];
            if (c == ',') {
                arg_byte(p, ',');
                p->jstate = (kind == ST_OBJECT) ? J_OBJ_NEED : J_ARR_NEED;
                break;
            }
            if ((kind == ST_OBJECT && c == '}') ||
                (kind == ST_ARRAY && c == ']')) {
                arg_byte(p, (char)c);
                p->depth--;
                after_value(p);
                break;
            }
            tool_error(p, "bad_json", off);
            break;
        }

        case J_OBJ_NEED:
            /* 逗号之后必须是 key 字符串，不允许直接 '}' */
            if (is_ws(c)) break;
            if (c != '"') { tool_error(p, "bad_json", off); break; }
            arg_byte(p, '"');
            p->u8_rem_j = 0;
            p->high_surr = 0;
            p->jstate = J_KEYSTR;
            break;

        case J_ARR_NEED:
            /* 逗号之后必须是一个值，不允许直接 ']' */
            if (is_ws(c)) break;
            if (c == ']' || c == ',') { tool_error(p, "bad_json", off); break; }
            begin_value(p, c, off);
            break;

        case J_STRING:
        case J_KEYSTR:
            if (raw_string_byte(p, c, off)) break;
            break;

        case J_ESCAPE: {
            int is_key = (p->lit_pos == 1);
            int back = is_key ? J_KEYSTR : J_STRING;
            switch (c) {
            case '"': arg_bytes(p, "\\\"", 2); p->jstate = back; break;
            case '\\': arg_bytes(p, "\\\\", 2); p->jstate = back; break;
            case '/': arg_byte(p, '/'); p->jstate = back; break;
            case 'b': arg_bytes(p, "\\b", 2); p->jstate = back; break;
            case 'f': arg_bytes(p, "\\f", 2); p->jstate = back; break;
            case 'n': arg_bytes(p, "\\n", 2); p->jstate = back; break;
            case 'r': arg_bytes(p, "\\r", 2); p->jstate = back; break;
            case 't': arg_bytes(p, "\\t", 2); p->jstate = back; break;
            case 'u':
                p->hex_count = 0;
                p->hex_val = 0;
                p->jstate = J_UHEX;
                break;
            default:
                tool_error(p, "bad_json", off);
                break;
            }
            break;
        }

        case J_UHEX: {
            int h = hexv(c);
            if (h < 0) { tool_error(p, "bad_json", off); break; }
            p->hex_val = (p->hex_val << 4) | (unsigned)h;
            if (++p->hex_count < 4) break;
            unsigned cp = p->hex_val;
            if (cp >= 0xD800 && cp <= 0xDBFF) {
                p->high_surr = cp;
                p->jstate = J_SURR;
                break;
            }
            if (cp >= 0xDC00 && cp <= 0xDFFF) {
                tool_error(p, "bad_json", off);
                break;
            }
            p->high_surr = 0;
            j_emit_cp(p, cp);
            p->jstate = (p->lit_pos == 1) ? J_KEYSTR : J_STRING;
            break;
        }

        case J_SURR: {
            /* 严格期待 '\' 'u' 加 4 位低位代理；hex_count: 4->反斜杠 5->u 6..9->hex */
            if (p->hex_count == 4) {
                if (c != '\\') { tool_error(p, "bad_json", off); break; }
                p->hex_count = 5;
                break;
            }
            if (p->hex_count == 5) {
                if (c != 'u') { tool_error(p, "bad_json", off); break; }
                p->hex_count = 6;
                p->hex_val = 0;
                break;
            }
            {
                int h = hexv(c);
                if (h < 0) { tool_error(p, "bad_json", off); break; }
                p->hex_val = (p->hex_val << 4) | (unsigned)h;
                if (++p->hex_count < 10) break;
                unsigned low = p->hex_val;
                if (low < 0xDC00 || low > 0xDFFF) {
                    tool_error(p, "bad_json", off);
                    break;
                }
                unsigned cp = 0x10000 +
                    ((p->high_surr - 0xD800) << 10) + (low - 0xDC00);
                p->high_surr = 0;
                p->hex_count = 0;
                j_emit_cp(p, cp);
                p->jstate = (p->lit_pos == 1) ? J_KEYSTR : J_STRING;
            }
            break;
        }

        case J_NUMBER: {
            int r = number_step(p, c);
            if (r == 0) { arg_byte(p, (char)c); break; }
            if (r < 0) { tool_error(p, "bad_json", off); break; }
            after_value(p);
            continue;           /* 数字结束，当前字节重放 */
        }

        case J_LITERAL: {
            static const char *names[3] = {"true", "false", "null"};
            const char *w = names[p->lit_kind];
            if (c != (unsigned char)w[p->lit_pos]) {
                tool_error(p, "bad_json", off);
                break;
            }
            arg_byte(p, (char)c);
            if ((size_t)++p->lit_pos == strlen(w)) after_value(p);
            break;
        }

        case J_CLOSESCAN:
            /* 顶层对象结束后允许空白，再逐字节匹配闭合标签 */
            if (p->close_match == 0 && is_ws(c)) break;
            if (c == (unsigned char)CLOSE_TAG[p->close_match]) {
                p->close_match++;
                if (p->close_match == CLOSE_LEN) {
                    flush_args(p);
                    emit(p, TC_END, NULL, 0, NULL, 0);
                    p->mode = M_TEXT;
                    p->tstate = T_NORMAL;
                    p->u8_remain = 0;
                    p->ret.len = 0;
                    p->total += idx + 1;
                    return idx + 1;
                }
            } else {
                tool_error(p, "bad_json", off - p->close_match);
            }
            break;

        default:
            tool_error(p, "bad_json", off);
            break;
        }

        if (p->mode != M_TOOL) {
            p->total += idx + 1;
            return idx + 1;     /* 已切恢复模式，剩余由上层续派 */
        }
        idx++;
    }
    p->total += n;
    return n;
}

/* ================================================================
 * 恢复模式：丢弃直到下一个完整闭合标签
 * ================================================================ */

static size_t recover_feed(tc_parser *p, const unsigned char *buf, size_t n) {
    for (size_t idx = 0; idx < n; idx++) {
        unsigned char c = buf[idx];
        if (c == (unsigned char)CLOSE_TAG[p->close_match]) {
            p->close_match++;
            if (p->close_match == CLOSE_LEN) {
                p->close_match = 0;
                p->mode = M_TEXT;
                p->tstate = T_NORMAL;
                p->u8_remain = 0;
                p->ret.len = 0;
                p->total += idx + 1;
                return idx + 1;
            }
        } else {
            p->close_match = (c == (unsigned char)CLOSE_TAG[0]) ? 1 : 0;
        }
    }
    p->total += n;
    return n;
}

/* ================================================================
 * 公开 API
 * ================================================================ */

tc_parser *tc_new(tc_sink sink, void *user) {
    tc_parser *p = (tc_parser *)calloc(1, sizeof *p);
    if (!p) return NULL;
    p->sink = sink;
    p->user = user;
    p->mode = M_TEXT;
    p->tstate = T_NORMAL;
    sb_init(&p->ret);
    sb_init(&p->text_out);
    sb_init(&p->arg_out);
    /* 预分配输出批量缓冲，保证内联快速路径可直接解引用 */
    if (sb_reserve(&p->text_out, OUT_CAP) || sb_reserve(&p->arg_out, OUT_CAP)) {
        tc_free(p);
        return NULL;
    }
    return p;
}

void tc_feed(tc_parser *p, const unsigned char *buf, size_t n) {
    size_t off = 0;
    while (off < n) {
        size_t used;
        if (p->mode == M_TEXT) used = text_feed(p, buf + off, n - off);
        else if (p->mode == M_TOOL) used = tool_feed(p, buf + off, n - off);
        else used = recover_feed(p, buf + off, n - off);
        off += used;
        /* 模式切换时 used 只覆盖到切换点；剩余字节下一轮按新模式续派 */
    }
}

void tc_finish(tc_parser *p) {
    if (p->mode == M_TEXT) {
        if (p->u8_remain) {
            text_fffd(p);
            p->ret.len = 0;
            p->u8_remain = 0;
        }
        text_drain_ret(p);
        p->ret.len = 0;
        flush_text(p);
    } else if (p->mode == M_TOOL) {
        flush_args(p);
        p->errors++;
        emit(p, TC_ERROR, NULL, 0, "unterminated", p->total);
    }
    /* M_RECOVER：EOF 静默结束 */
}

void tc_free(tc_parser *p) {
    if (!p) return;
    free(p->ret.p);
    free(p->text_out.p);
    free(p->arg_out.p);
    free(p);
}

unsigned long long tc_bytes(const tc_parser *p) { return p->total; }
long long tc_tools(const tc_parser *p) { return p->tools; }
long long tc_errors(const tc_parser *p) { return p->errors; }
