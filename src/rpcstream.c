#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum { TEXT = 1, JSONRPC = 2, EOF_STREAM = 3, END_MSG = 1 };
enum { HEADER_SIZE = 8, MIB = 1024 * 1024, READ_SIZE = 65536 };
static const uint64_t fnv_offset = UINT64_C(0xcbf29ce484222325);
static const uint64_t fnv_prime = UINT64_C(0x100000001b3);

typedef struct {
    unsigned char *data;
    size_t len, cap;
} Bytes;

static void *resize(void *p, size_t count, size_t width)
{
    if (count > SIZE_MAX / width || !(p = realloc(p, count * width))) {
        fputs("out of memory\n", stderr);
        exit(2);
    }
    return p;
}

static size_t capacity(size_t current, size_t needed)
{
    size_t cap = current ? current : 64;
    while (cap < needed) {
        if (cap > SIZE_MAX / 2)
            return needed;
        cap *= 2;
    }
    return cap;
}

static void append(Bytes *b, const unsigned char *p, size_t n)
{
    if (!n)
        return;
    if (n > SIZE_MAX - b->len) {
        fputs("input too large for this platform\n", stderr);
        exit(2);
    }
    if (n > b->cap - b->len) {
        b->cap = capacity(b->cap, b->len + n);
        b->data = resize(b->data, b->cap, 1);
    }
    memcpy(b->data + b->len, p, n);
    b->len += n;
}

static void release(Bytes *b)
{
    free(b->data);
    *b = (Bytes){0};
}

static void json_quote(FILE *out, const unsigned char *p, size_t n)
{
    static const char hex[] = "0123456789abcdef";
    fputc('"', out);
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = p[i];
        if (c >= 0x20 && c != '"' && c != '\\') {
            fputc(c, out);
            continue;
        }
        switch (c) {
        case '"':  fputs("\\\"", out); break;
        case '\\': fputs("\\\\", out); break;
        case '\b': fputs("\\b", out); break;
        case '\f': fputs("\\f", out); break;
        case '\n': fputs("\\n", out); break;
        case '\r': fputs("\\r", out); break;
        case '\t': fputs("\\t", out); break;
        default: {
            char escape[] = {'\\', 'u', '0', '0', hex[c >> 4], hex[c & 15]};
            fwrite(escape, 1, sizeof escape, out);
            break;
        }
        }
    }
    fputc('"', out);
}

typedef struct {
    unsigned char bytes[4];
    unsigned char len, width, low, high;
} Utf8;

static bool utf8_start(Utf8 *u, unsigned char c)
{
    if (c < 0xc2 || c > 0xf4)
        return false;
    u->bytes[0] = c;
    u->len = 1;
    u->width = c < 0xe0 ? 2 : (c < 0xf0 ? 3 : 4);
    u->low = c == 0xe0 ? 0xa0 : (c == 0xf0 ? 0x90 : 0x80);
    u->high = c == 0xed ? 0x9f : (c == 0xf4 ? 0x8f : 0xbf);
    return true;
}

static bool utf8_next(Utf8 *u, unsigned char c)
{
    if (u->len >= u->width || u->len >= sizeof u->bytes ||
        c < u->low || c > u->high)
        return false;
    u->bytes[u->len++] = c;
    u->low = 0x80;
    u->high = 0xbf;
    return true;
}

typedef struct {
    size_t end;
    bool think;
} Segment;

typedef struct {
    Bytes content;
    Segment *segments;
    size_t count, cap;
    Utf8 utf8;
    unsigned matched;
    bool think;
} Text;

static void text_append(Text *t, const unsigned char *p, size_t n)
{
    if (!n)
        return;
    if (!t->count || t->segments[t->count - 1].think != t->think) {
        if (t->count == t->cap) {
            t->cap = capacity(t->cap, t->count + 1);
            t->segments = resize(t->segments, t->cap, sizeof *t->segments);
        }
        t->segments[t->count++].think = t->think;
    }
    append(&t->content, p, n);
    t->segments[t->count - 1].end = t->content.len;
}

static void text_replacement(Text *t)
{
    static const unsigned char replacement[] = {0xef, 0xbf, 0xbd};
    text_append(t, replacement, sizeof replacement);
    t->utf8.len = 0;
}

static void text_bytes(Text *t, const unsigned char *p, size_t n)
{
    size_t i = 0;
    while (i < n) {
        unsigned char c = p[i];
        if (t->utf8.len) {
            if (!utf8_next(&t->utf8, c)) {
                text_replacement(t);
                continue;
            }
            ++i;
            if (t->utf8.len == t->utf8.width) {
                text_append(t, t->utf8.bytes, t->utf8.len);
                t->utf8.len = 0;
            }
        } else if (c < 0x80) {
            text_append(t, p + i, 1);
            ++i;
        } else {
            if (!utf8_start(&t->utf8, c))
                text_replacement(t);
            ++i;
        }
    }
}

static const unsigned char *text_marker(const Text *t)
{
    return (const unsigned char *)(t->think ? "</think>" : "<think>");
}

static void text_feed(Text *t, const unsigned char *p, size_t n)
{
    while (n) {
        if (t->matched) {
            const unsigned char *tag = text_marker(t);
            if (*p == tag[t->matched]) {
                ++t->matched;
                ++p;
                --n;
                if (!tag[t->matched]) {
                    if (t->utf8.len)
                        text_replacement(t);
                    t->think = !t->think;
                    t->matched = 0;
                }
                continue;
            }
            text_bytes(t, tag, t->matched);
            t->matched = 0;
        }
        const unsigned char *next = memchr(p, '<', n);
        size_t literal = next ? (size_t)(next - p) : n;
        text_bytes(t, p, literal);
        if (!next)
            break;
        t->matched = 1;
        p = next + 1;
        n -= literal + 1;
    }
}

static void text_boundary(Text *t)
{
    text_bytes(t, text_marker(t), t->matched);
    t->matched = 0;
    if (t->utf8.len)
        text_replacement(t);
}

static void text_release(Text *t)
{
    release(&t->content);
    free(t->segments);
    t->segments = NULL;
    t->count = t->cap = 0;
}

enum { OBJ_FIRST, OBJ_KEY, OBJ_COLON, OBJ_VALUE, OBJ_NEXT,
       ARR_FIRST, ARR_VALUE, ARR_NEXT };
enum { LEX_NONE, LEX_STRING, LEX_NUMBER, LEX_LITERAL };
enum { STR_BODY, STR_ESCAPE, STR_HEX, STR_PAIR_SLASH, STR_PAIR_U };
enum { CAP_NONE, CAP_KEY, CAP_METHOD, CAP_VERSION };
enum { KEY_OTHER, KEY_METHOD, KEY_VERSION, KEY_PARAMS };
enum { NUM_MINUS, NUM_ZERO, NUM_INT, NUM_DOT, NUM_FRAC,
       NUM_E, NUM_SIGN, NUM_EXP };

typedef struct {
    Bytes stack;
    unsigned lex, str_state, capture, root_key, number;
    unsigned hex_left, codepoint, high_surrogate, literal_pos;
    unsigned char name[7];
    size_t name_len, size;
    const char *literal;
    Utf8 utf8;
    Bytes method;
    unsigned char params[512];
    size_t params_len;
    bool params_limit;
    bool started, done, bad, key_string, method_ok, version_ok;
    bool hashing, have_params;
} Rpc;

static bool ws(unsigned char c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}

static bool digit(unsigned char c)
{
    return c >= '0' && c <= '9';
}

static void remember_param_byte(Rpc *r, unsigned char c)
{
    if (!r->hashing)
        return;
    if (r->params_len == sizeof r->params) {
        r->params_limit = true;
        return;
    }
    r->params[r->params_len++] = c;
}

static unsigned hex_value(unsigned char c)
{
    if (digit(c))
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return 16;
}

static void capture_bytes(Rpc *r, const unsigned char *p, size_t n)
{
    if (r->capture == CAP_METHOD) {
        append(&r->method, p, n);
    } else if (r->capture != CAP_NONE && r->name_len <= sizeof r->name) {
        if (n <= sizeof r->name - r->name_len) {
            memcpy(r->name + r->name_len, p, n);
            r->name_len += n;
        } else {
            r->name_len = sizeof r->name + 1;
        }
    }
}

static void capture_codepoint(Rpc *r, unsigned cp)
{
    unsigned char p[4];
    size_t n;
    if (cp < 0x80) {
        p[0] = (unsigned char)cp;
        n = 1;
    } else if (cp < 0x800) {
        p[0] = (unsigned char)(0xc0 | (cp >> 6));
        p[1] = (unsigned char)(0x80 | (cp & 63));
        n = 2;
    } else if (cp < 0x10000) {
        p[0] = (unsigned char)(0xe0 | (cp >> 12));
        p[1] = (unsigned char)(0x80 | ((cp >> 6) & 63));
        p[2] = (unsigned char)(0x80 | (cp & 63));
        n = 3;
    } else {
        p[0] = (unsigned char)(0xf0 | (cp >> 18));
        p[1] = (unsigned char)(0x80 | ((cp >> 12) & 63));
        p[2] = (unsigned char)(0x80 | ((cp >> 6) & 63));
        p[3] = (unsigned char)(0x80 | (cp & 63));
        n = 4;
    }
    capture_bytes(r, p, n);
}

static bool named(const Rpc *r, const char *name, size_t n)
{
    return r->name_len == n && memcmp(r->name, name, n) == 0;
}

static void value_done(Rpc *r)
{
    if (!r->stack.len) {
        r->done = true;
        return;
    }
    if (r->stack.len == 1)
        r->hashing = false;
    unsigned char *stage = &r->stack.data[r->stack.len - 1];
    *stage = *stage == OBJ_VALUE ? OBJ_NEXT : ARR_NEXT;
}

static void finish_string(Rpc *r)
{
    r->lex = LEX_NONE;
    switch (r->capture) {
    case CAP_KEY:
        r->root_key = KEY_OTHER;
        if (named(r, "method", 6))
            r->root_key = KEY_METHOD;
        else if (named(r, "jsonrpc", 7))
            r->root_key = KEY_VERSION;
        else if (named(r, "params", 6))
            r->root_key = KEY_PARAMS;
        break;
    case CAP_METHOD: r->method_ok = true; break;
    case CAP_VERSION: r->version_ok = named(r, "2.0", 3); break;
    default: break;
    }
    if (r->key_string)
        r->stack.data[r->stack.len - 1] = OBJ_COLON;
    else
        value_done(r);
}

static void start_string(Rpc *r, bool key, unsigned capture)
{
    r->lex = LEX_STRING;
    r->str_state = STR_BODY;
    r->key_string = key;
    r->capture = capture;
    r->name_len = 0;
}

static bool string_byte(Rpc *r, unsigned char c)
{
    switch (r->str_state) {
    case STR_PAIR_SLASH:
        if (c == '\\') {
            r->str_state = STR_PAIR_U;
            return true;
        }
        capture_codepoint(r, 0xfffd);
        r->high_surrogate = 0;
        r->str_state = STR_BODY;
        break;
    case STR_PAIR_U:
        if (c == 'u') {
            r->str_state = STR_HEX;
            r->hex_left = 4;
            r->codepoint = 0;
            return true;
        }
        capture_codepoint(r, 0xfffd);
        r->high_surrogate = 0;
        r->str_state = STR_ESCAPE;
        return string_byte(r, c);
    case STR_HEX: {
        unsigned h = hex_value(c);
        if (h == 16)
            return false;
        r->codepoint = (r->codepoint << 4) | h;
        if (--r->hex_left)
            return true;
        unsigned cp = r->codepoint;
        if (r->high_surrogate) {
            if (cp >= 0xdc00 && cp <= 0xdfff) {
                cp = 0x10000 + ((r->high_surrogate - 0xd800) << 10) + (cp - 0xdc00);
            } else {
                capture_codepoint(r, 0xfffd);
            }
            r->high_surrogate = 0;
        }
        if (cp >= 0xd800 && cp <= 0xdbff) {
            r->high_surrogate = cp;
            r->str_state = STR_PAIR_SLASH;
            return true;
        }
        if (cp >= 0xdc00 && cp <= 0xdfff)
            cp = 0xfffd;
        r->str_state = STR_BODY;
        capture_codepoint(r, cp);
        return true;
    }
    case STR_ESCAPE:
        r->str_state = STR_BODY;
        switch (c) {
        case '"': case '\\': case '/': break;
        case 'b': c = '\b'; break;
        case 'f': c = '\f'; break;
        case 'n': c = '\n'; break;
        case 'r': c = '\r'; break;
        case 't': c = '\t'; break;
        case 'u':
            r->str_state = STR_HEX;
            r->hex_left = 4;
            r->codepoint = 0;
            return true;
        default: return false;
        }
        capture_bytes(r, &c, 1);
        return true;
    default:
        break;
    }
    if (r->utf8.len) {
        if (!utf8_next(&r->utf8, c))
            return false;
        if (r->utf8.len == r->utf8.width) {
            capture_bytes(r, r->utf8.bytes, r->utf8.len);
            r->utf8.len = 0;
        }
    } else if (c == '"') {
        finish_string(r);
    } else if (c == '\\') {
        r->str_state = STR_ESCAPE;
    } else if (c >= 0x80) {
        return utf8_start(&r->utf8, c);
    } else {
        capture_bytes(r, &c, 1);
    }
    return true;
}

static bool number_complete(unsigned state)
{
    return state == NUM_ZERO || state == NUM_INT || state == NUM_FRAC || state == NUM_EXP;
}

static bool number_byte(Rpc *r, unsigned char c)
{
    if (digit(c)) {
        switch (r->number) {
        case NUM_MINUS: r->number = c == '0' ? NUM_ZERO : NUM_INT; return true;
        case NUM_INT: case NUM_FRAC: case NUM_EXP: return true;
        case NUM_DOT: r->number = NUM_FRAC; return true;
        case NUM_E: case NUM_SIGN: r->number = NUM_EXP; return true;
        default: return false;
        }
    }
    if ((c == 'e' || c == 'E') &&
        (r->number == NUM_ZERO || r->number == NUM_INT || r->number == NUM_FRAC)) {
        r->number = NUM_E;
        return true;
    }
    if (c == '.' && (r->number == NUM_ZERO || r->number == NUM_INT)) {
        r->number = NUM_DOT;
        return true;
    }
    if ((c == '+' || c == '-') && r->number == NUM_E) {
        r->number = NUM_SIGN;
        return true;
    }
    return false;
}

static bool start_value(Rpc *r, unsigned char c)
{
    unsigned capture = CAP_NONE;
    if (r->stack.len == 1 && r->stack.data[0] == OBJ_VALUE) {
        switch (r->root_key) {
        case KEY_METHOD:
            r->method_ok = false;
            r->method.len = 0;
            capture = CAP_METHOD;
            break;
        case KEY_VERSION:
            r->version_ok = false;
            capture = CAP_VERSION;
            break;
        case KEY_PARAMS:
            r->have_params = r->hashing = true;
            r->params_len = 0;
            break;
        default: break;
        }
    }
    remember_param_byte(r, c);
    if (c == '{' || c == '[') {
        unsigned char stage = c == '{' ? OBJ_FIRST : ARR_FIRST;
        append(&r->stack, &stage, 1);
    } else if (c == '"') {
        start_string(r, false, capture);
    } else if (c == '-' || digit(c)) {
        r->lex = LEX_NUMBER;
        r->number = c == '-' ? NUM_MINUS : (c == '0' ? NUM_ZERO : NUM_INT);
    } else if (c == 't' || c == 'f' || c == 'n') {
        r->lex = LEX_LITERAL;
        r->literal = c == 't' ? "true" : (c == 'f' ? "false" : "null");
        r->literal_pos = 1;
    } else {
        return false;
    }
    return true;
}

static bool rpc_byte(Rpc *r, unsigned char c)
{
    switch (r->lex) {
    case LEX_STRING:
        remember_param_byte(r, c);
        return string_byte(r, c);
    case LEX_LITERAL:
        if (c != (unsigned char)r->literal[r->literal_pos++])
            return false;
        remember_param_byte(r, c);
        if (!r->literal[r->literal_pos]) {
            r->lex = LEX_NONE;
            value_done(r);
        }
        return true;
    case LEX_NUMBER:
        if (number_byte(r, c)) {
            remember_param_byte(r, c);
            return true;
        }
        if (!number_complete(r->number))
            return false;
        r->lex = LEX_NONE;
        value_done(r);
        break;
    default:
        break;
    }
    if (ws(c)) {
        remember_param_byte(r, c);
        return true;
    }
    if (r->done)
        return true;
    if (!r->stack.len)
        return c == '{' && start_value(r, c);

    unsigned char *stage = &r->stack.data[r->stack.len - 1];
    switch (*stage) {
    case OBJ_FIRST:
        if (c == '}')
            break;
        /* fall through */
    case OBJ_KEY:
        if (c != '"')
            return false;
        remember_param_byte(r, c);
        start_string(r, true, r->stack.len == 1 ? CAP_KEY : CAP_NONE);
        return true;
    case OBJ_COLON:
        if (c != ':')
            return false;
        remember_param_byte(r, c);
        *stage = OBJ_VALUE;
        return true;
    case OBJ_VALUE:
    case ARR_VALUE:
        return start_value(r, c);
    case ARR_FIRST:
        if (c != ']')
            return start_value(r, c);
        break;
    case OBJ_NEXT:
    case ARR_NEXT:
        if (c == ',') {
            remember_param_byte(r, c);
            *stage = *stage == OBJ_NEXT ? OBJ_KEY : ARR_VALUE;
            return true;
        }
        if (c != (*stage == OBJ_NEXT ? '}' : ']'))
            return false;
        break;
    default:
        return false;
    }
    remember_param_byte(r, c);
    --r->stack.len;
    value_done(r);
    return true;
}

static void rpc_feed(Rpc *r, const unsigned char *p, size_t n)
{
    for (size_t i = 0; i < n && !r->bad && !r->params_limit; ++i)
        r->bad = !rpc_byte(r, p[i]);
}

static uint64_t params_hash(const Rpc *r)
{
    static const unsigned char null_value[] = "null";
    const unsigned char *p = r->have_params ? r->params : null_value;
    size_t len = r->have_params ? r->params_len : sizeof null_value - 1;
    uint64_t hash = fnv_offset;
    bool quoted = false;
    bool escaped = false;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = p[i];
        if (!quoted && ws(c))
            continue;
        hash = (hash ^ c) * fnv_prime;
        if (escaped) {
            escaped = false;
        } else if (quoted && c == '\\') {
            escaped = true;
        } else if (c == '"') {
            quoted = !quoted;
        }
    }
    return hash;
}

typedef struct {
    Text text;
    Rpc rpc;
    uint16_t text_id, rpc_id;
} Session;

typedef struct {
    FILE *out;
    size_t input_bytes, frames, events, text, think, rpc, eof;
} Output;

static bool error_event(Output *o, unsigned id, const char *code)
{
    fprintf(o->out, "{\"stream\":%u,\"type\":\"error\",\"code\":\"%s\"}\n", id, code);
    return false;
}

static void text_end(Output *o, uint16_t id, Text *t)
{
    text_boundary(t);
    size_t start = 0;
    for (size_t i = 0; i < t->count; ++i) {
        const Segment *seg = &t->segments[i];
        fprintf(o->out, "{\"stream\":%u,\"type\":\"%s\",\"content\":",
                (unsigned)id, seg->think ? "think" : "text");
        json_quote(o->out, t->content.data + start, seg->end - start);
        fputs("}\n", o->out);
        start = seg->end;
        ++o->events;
        if (seg->think)
            ++o->think;
        else
            ++o->text;
    }
    text_release(t);
}

static bool rpc_end(Output *o, uint16_t id, Rpc *r)
{
    if (r->bad || !r->done || !r->version_ok || !r->method_ok)
        return error_event(o, id, "INVALID_JSONRPC");
    fprintf(o->out, "{\"stream\":%u,\"type\":\"rpc\",\"method\":", (unsigned)id);
    json_quote(o->out, r->method.data, r->method.len);
    fprintf(o->out, ",\"params_hash\":\"%016" PRIx64 "\"}\n", params_hash(r));
    ++o->events;
    ++o->rpc;
    release(&r->method);
    release(&r->stack);
    *r = (Rpc){0};
    return true;
}

static bool eof_event(Output *o, uint16_t id, Session *s)
{
    if (s->text.think)
        return error_event(o, id, "UNCLOSED_THINK");
    if (s->rpc.started)
        return error_event(o, id, "INCOMPLETE_RPC");
    text_release(&s->text);
    fprintf(o->out, "{\"stream\":%u,\"type\":\"eof\"}\n", (unsigned)id);
    ++o->events;
    ++o->eof;
    return true;
}

static uint16_t read_id(const unsigned char *h)
{
    return (uint16_t)(((unsigned)h[0] << 8) | h[1]);
}

static uint32_t read_len(const unsigned char *h)
{
    return ((uint32_t)h[4] << 24) | ((uint32_t)h[5] << 16) |
           ((uint32_t)h[6] << 8) | h[7];
}

static const char *frame_error(unsigned type, uint32_t len)
{
    if (type != TEXT && type != JSONRPC && type != EOF_STREAM)
        return "INVALID_FRAME_TYPE";
    if (len > MIB)
        return "FRAME_TOO_LARGE";
    if (type == EOF_STREAM && len)
        return "INVALID_EOF";
    return NULL;
}

typedef struct {
    size_t max, *items, count, cursor;
    uint64_t random;
    bool randomize;
} Chunks;

static bool decimal(const char *s, const char *end, uint64_t max, uint64_t *out)
{
    if (s == end)
        return false;
    uint64_t n = 0;
    while (s != end) {
        unsigned char c = (unsigned char)*s++;
        if (!digit(c) || n > (max - (c - '0')) / 10)
            return false;
        n = n * 10 + (c - '0');
    }
    *out = n;
    return true;
}

static bool number_arg(const char *s, uint64_t max, uint64_t *out)
{
    return decimal(s, s + strlen(s), max, out);
}

static bool chunk_file(Chunks *chunks, const char *path)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return false;
    size_t cap = 0;
    int c = fgetc(f);
    bool ok = true;
    while (c != EOF) {
        if (isspace((unsigned char)c)) {
            c = fgetc(f);
            continue;
        }
        size_t n = 0;
        while (c != EOF && digit((unsigned char)c)) {
            n = n * 10 + (size_t)(c - '0');
            if (n > 16 * MIB)
                break;
            c = fgetc(f);
        }
        if (!n || n > 16 * MIB || (c != EOF && !isspace((unsigned char)c))) {
            ok = false;
            break;
        }
        if (chunks->count == cap) {
            cap = capacity(cap, chunks->count + 1);
            chunks->items = resize(chunks->items, cap, sizeof *chunks->items);
        }
        chunks->items[chunks->count++] = n;
    }
    ok = ok && chunks->count && !ferror(f);
    fclose(f);
    return ok;
}

static bool chunk_spec(Chunks *chunks, const char *s)
{
    uint64_t n;
    if (strncmp(s, "file:", 5) == 0)
        return chunk_file(chunks, s + 5);
    if (strncmp(s, "rand:", 5) == 0) {
        const char *colon = strchr(s + 5, ':');
        if (!colon || !decimal(s + 5, colon, UINT64_MAX, &chunks->random))
            return false;
        s = colon + 1;
        chunks->randomize = true;
    }
    if (!number_arg(s, 16 * MIB, &n) || !n)
        return false;
    chunks->max = (size_t)n;
    return true;
}

static uint64_t next_random(uint64_t *state)
{
    uint64_t x = (*state += UINT64_C(0x9e3779b97f4a7c15));
    x = (x ^ (x >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)) * UINT64_C(0x94d049bb133111eb);
    return x ^ (x >> 31);
}

static size_t chunk_next(Chunks *chunks)
{
    if (chunks->count) {
        size_t n = chunks->items[chunks->cursor++];
        if (chunks->cursor == chunks->count)
            chunks->cursor = 0;
        return n;
    }
    if (chunks->randomize)
        return (size_t)(next_random(&chunks->random) % chunks->max) + 1;
    return chunks->max;
}

typedef struct FrameCopy {
    struct FrameCopy *next;
    unsigned char payload[];
} FrameCopy;

static size_t read_part(FILE *in, Chunks *chunks, void *dst, size_t wanted)
{
    size_t count = chunk_next(chunks);
    return fread(dst, 1, count < wanted ? count : wanted, in);
}

static bool frame_event(Output *o, Session *s, uint16_t id, unsigned type,
                        unsigned flags, const unsigned char *body, size_t len)
{
    if (type == EOF_STREAM) {
        ++o->frames;
        return eof_event(o, id, s);
    }
    if (type == TEXT) {
        s->text_id = id;
        text_feed(&s->text, body, len);
        text_boundary(&s->text);
        ++o->frames;
        if (flags & END_MSG)
            text_end(o, id, &s->text);
        return true;
    }
    Rpc *r = &s->rpc;
    s->rpc_id = id;
    if (len > MIB - r->size)
        return error_event(o, id, "MSG_TOO_LARGE");
    r->started = true;
    r->size += len;
    rpc_feed(r, body, len);
    ++o->frames;
    if (r->params_limit)
        return error_event(o, id, "PARAM_BUF_LIMIT");
    return !(flags & END_MSG) || rpc_end(o, id, r);
}

static bool replay(FILE *in, Output *o, Chunks *chunks)
{
    Session session = {0};
    FrameCopy *copies = NULL;
    bool ok = true;
    while (true) {
        unsigned char header[HEADER_SIZE];
        size_t got = read_part(in, chunks, header, sizeof header);
        if (!got && feof(in))
            break;
        uint16_t id = got >= 2 ? read_id(header) : 0;
        if (got != HEADER_SIZE) {
            ok = error_event(o, id, "TRUNCATED_FRAME");
            break;
        }
        unsigned type = header[2];
        unsigned flags = header[3];
        uint32_t len = read_len(header);
        const char *code = frame_error(type, len);
        if (code) {
            ok = error_event(o, id, code);
            break;
        }
        FrameCopy *frame = resize(NULL, sizeof *frame + len, 1);
        frame->next = copies;
        copies = frame;
        if (len && read_part(in, chunks, frame->payload, len) != len) {
            ok = error_event(o, id, "TRUNCATED_FRAME");
            break;
        }
        if (!frame_event(o, &session, id, type, flags, frame->payload, len)) {
            ok = false;
            break;
        }
    }
    if (ok && session.text.think)
        ok = error_event(o, session.text_id, "UNCLOSED_THINK");
    if (ok && session.rpc.started)
        ok = error_event(o, session.rpc_id, "INCOMPLETE_RPC");
    while (copies) {
        FrameCopy *frame = copies;
        copies = frame->next;
        free(frame);
    }
    text_release(&session.text);
    release(&session.rpc.method);
    release(&session.rpc.stack);
    return ok;
}

static int parse(FILE *in, Output *o, Chunks *chunks)
{
    unsigned char block[READ_SIZE];
    Bytes input = {0};
    size_t n;
    while ((n = fread(block, 1, sizeof block, in)) != 0)
        append(&input, block, n);
    o->input_bytes = input.len;
    int status = 0;
    if (ferror(in)) {
        fputs("could not read input\n", stderr);
        status = 2;
    } else if (input.len) {
        FILE *buffer = fmemopen(input.data, input.len, "rb");
        if (buffer) {
            status = replay(buffer, o, chunks) ? 0 : 1;
            fclose(buffer);
        } else {
            fputs("could not open input buffer\n", stderr);
            status = 2;
        }
    }
    release(&input);
    return status;
}

static bool put_frame(FILE *out, unsigned id, unsigned type, unsigned flags,
                      const void *data, size_t len, uint64_t *bytes)
{
    unsigned char h[] = {(unsigned char)(id >> 8), (unsigned char)id,
        (unsigned char)type, (unsigned char)flags, (unsigned char)(len >> 24),
        (unsigned char)(len >> 16), (unsigned char)(len >> 8), (unsigned char)len};
    if (fwrite(h, 1, sizeof h, out) != sizeof h ||
        (len && fwrite(data, 1, len, out) != len))
        return false;
    *bytes += sizeof h + len;
    return true;
}

static bool generate(FILE *out, uint64_t mb, uint64_t seed)
{
    unsigned char body[4096];
    uint64_t bytes = 0;
    while (bytes < mb * MIB) {
        for (unsigned id = 1; id <= 8; ++id) {
            if (!put_frame(out, id, TEXT, 0, "visible<thi", 11, &bytes))
                return false;
        }
        for (unsigned id = 1; id <= 8; ++id) {
            unsigned other = id % 8 + 1;
            unsigned nonce = (unsigned)(next_random(&seed) & 65535);
            char rpc[200];
            int len = snprintf(rpc, sizeof rpc,
                "{\"jsonrpc\":\"2.0\", \"method\":\"route.%u\", \"params\": {\"nonce\":%u, \"ok\":true}}",
                other, nonce);
            if (len < 0 || (size_t)len >= sizeof rpc)
                return false;
            size_t cut = 5 + nonce % 37;
            if (!put_frame(out, other, JSONRPC, 0, rpc, cut, &bytes) ||
                !put_frame(out, id, TEXT, 0, "nk>\xf0\x9f", 5, &bytes) ||
                !put_frame(out, other, JSONRPC, END_MSG, rpc + cut, (size_t)len - cut, &bytes))
                return false;
            body[0] = 0x9a;
            body[1] = 0x80;
            memset(body + 2, (int)('a' + nonce % 26), sizeof body - 6);
            memcpy(body + sizeof body - 4, "</th", 4);
            if (!put_frame(out, id, TEXT, 0, body, sizeof body, &bytes))
                return false;
        }
        for (unsigned id = 1; id <= 8; ++id) {
            if (!put_frame(out, id, TEXT, END_MSG, "ink>tail", 8, &bytes))
                return false;
        }
    }
    for (unsigned id = 1; id <= 8; ++id) {
        if (!put_frame(out, id, EOF_STREAM, 0, NULL, 0, &bytes))
            return false;
    }
    return fflush(out) == 0;
}

static double now(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
        return 0.0;
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static uintmax_t max_rss(void)
{
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0)
        return 0;
#ifdef __APPLE__
    return (uintmax_t)ru.ru_maxrss;
#else
    return (uintmax_t)ru.ru_maxrss * 1024;
#endif
}

static void stats(FILE *f, const Output *o, double seconds, bool bench)
{
    fputc('{', f);
    if (bench)
        fprintf(f, "\"mb_s\":%.2f,", seconds > 0 ? (double)o->input_bytes / MIB / seconds : 0);
    fprintf(f, "\"seconds\":%.6f,\"max_rss\":%" PRIuMAX ",\"input_bytes\":%zu,"
               "\"frames\":%zu,\"events\":%zu,\"text\":%zu,\"think\":%zu,\"rpc\":%zu,\"eof\":%zu}\n",
            seconds, max_rss(), o->input_bytes, o->frames, o->events, o->text, o->think, o->rpc, o->eof);
}

static int run_gen(const char *path, const char *size, const char *seed_spec)
{
    uint64_t mb, seed;
    if (!number_arg(size, 4096, &mb) || !mb || !number_arg(seed_spec, UINT64_MAX, &seed))
        return 2;
    FILE *out = fopen(path, "wb");
    if (!out) {
        perror(path);
        return 2;
    }
    bool ok = generate(out, mb, seed);
    if (fclose(out) != 0)
        ok = false;
    if (!ok)
        fputs("could not write generated stream\n", stderr);
    return ok ? 0 : 2;
}

static int run_bench(void)
{
    FILE *in = tmpfile();
    FILE *sink = fopen("/dev/null", "wb");
    int status = 2;
    if (in && sink && generate(in, 32, 20261208) && fseek(in, 0, SEEK_SET) == 0) {
        Output o = {.out = sink};
        Chunks chunks = {.max = READ_SIZE};
        double start = now();
        status = parse(in, &o, &chunks);
        if (fflush(sink) != 0)
            status = 2;
        double seconds = now() - start;
        if (!status)
            stats(stdout, &o, seconds, true);
    }
    if (status)
        fputs("benchmark could not complete\n", stderr);
    if (in)
        fclose(in);
    if (sink)
        fclose(sink);
    return status;
}

static int usage(void)
{
    fputs("usage: rpcstream [--chunk-spec SPEC] [--stats] [INPUT]\n"
          "       rpcstream gen <out.mux> <mb> <seed>\n"
          "       rpcstream bench\n", stderr);
    return 2;
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "gen") == 0)
        return argc == 5 ? run_gen(argv[2], argv[3], argv[4]) : usage();
    if (argc > 1 && strcmp(argv[1], "bench") == 0)
        return argc == 2 ? run_bench() : usage();

    Chunks chunks = {.max = READ_SIZE};
    bool want_stats = false, custom_chunks = false;
    const char *path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--stats") == 0) {
            want_stats = true;
        } else if (strcmp(argv[i], "--chunk-spec") == 0 && i + 1 < argc && !custom_chunks &&
                   chunk_spec(&chunks, argv[++i])) {
            custom_chunks = true;
        } else if (!path && (argv[i][0] != '-' || strcmp(argv[i], "-") == 0)) {
            path = argv[i];
        } else {
            free(chunks.items);
            return usage();
        }
    }
    FILE *in = !path || strcmp(path, "-") == 0 ? stdin : fopen(path, "rb");
    if (!in) {
        perror(path);
        free(chunks.items);
        return 2;
    }
    Output out = {.out = stdout};
    double start = now();
    int status = parse(in, &out, &chunks);
    if (fflush(stdout) != 0 || ferror(stdout))
        status = 2;
    if (want_stats)
        stats(stderr, &out, now() - start, false);
    if (in != stdin)
        fclose(in);
    free(chunks.items);
    return status;
}
