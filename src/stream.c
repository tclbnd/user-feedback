#include "stream.h"
#include "syntax.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

enum { STREAMS = 65536, HEADER = 10, FIN = 1, PUSH = 2,
       RESP_DEPTH = 256, BULK_BYTES = 512, TEXT_BYTES = 4096 };

static const unsigned char open_tag[] = "<tool_call>";
static const unsigned char close_tag[] = "</tool_call>";

typedef struct {
    Json json;
    Utf8 utf8;
    unsigned char *piece;
    size_t used, tag, width;
    unsigned char rune[4];
    bool tags, tool;
} Text;

typedef struct {
    uint64_t remaining;
    unsigned char kind;
    bool push;
} Level;

typedef enum { VALUE, SIMPLE, SIMPLE_LF, NUM, NUM_LF, FORMAT, BODY,
               BODY_CR, BODY_LF, CHUNK } Stage;

typedef struct {
    Stage stage;
    unsigned char kind, format[4];
    size_t depth, fmt_size;
    Level levels[RESP_DEPTH];
    Text text;
    uint64_t number, left;
    bool has_sign, negative, digit, zero, question;
    bool streamed, value_push, packet_push;
} Stream;

struct Parser {
    FILE *out;
    uint64_t events;
    Stream *shared;
    unsigned char blocked[STREAMS];
    unsigned char head[HEADER], flags;
    uint16_t id;
    uint32_t remaining;
    bool failed, stopped;
};

static void event(Parser *p, uint16_t id, const char *type)
{
    ++p->events;
    if (p->out) fprintf(p->out, "{\"stream\":%u,\"type\":\"%s\"", (unsigned)id, type);
}

static void seal(Parser *p)
{
    if (p->out) fputs("}\n", p->out);
}

static void marker(Parser *p, uint16_t id, const char *type)
{
    event(p, id, type);
    seal(p);
}

static void unsigned_event(Parser *p, uint16_t id, const char *type,
                           const char *key, uint64_t value)
{
    event(p, id, type);
    if (p->out) fprintf(p->out, ",\"%s\":%" PRIu64, key, value);
    seal(p);
}

static void text_event(Parser *p, const unsigned char *data, size_t n)
{
    event(p, p->id, "text");
    if (p->out) {
        fputs(",\"content\":", p->out);
        write_string(p->out, data, n);
    }
    seal(p);
}

static void text_flush(Parser *p, Text *t)
{
    if (t->used) text_event(p, t->piece, t->used);
    t->used = 0;
}

static bool text_ascii(Parser *p, Text *t, const unsigned char *data, size_t n)
{
    for (size_t i = 0; i < n; ++i) {
        if (!t->piece) {
            t->piece = malloc(TEXT_BYTES);
            if (!t->piece) return false;
        }
        t->piece[t->used++] = data[i];
        if (t->used == TEXT_BYTES) text_flush(p, t);
    }
    return true;
}

static void tool_event(Parser *p, Text *t)
{
    event(p, p->id, "tool_call");
    if (p->out) {
        fputs(",\"params\":", p->out);
        fwrite(t->json.compact.data, 1, t->json.compact.size, p->out);
        fprintf(p->out, ",\"params_hash\":\"%016" PRIx64 "\"", t->json.hash);
    }
    seal(p);
    if (t->json.compact.capacity > TEXT_BYTES * 2) {
        free(t->json.compact.data);
        t->json.compact = (Bytes){0};
    }
}

static bool replacement(Parser *p, Text *t)
{
    const unsigned char rune[] = {0xef, 0xbf, 0xbd};
    t->utf8 = (Utf8){0};
    t->width = 0;
    if (t->used + sizeof rune > TEXT_BYTES) text_flush(p, t);
    return text_ascii(p, t, rune, sizeof rune);
}

static const char *text_byte(Parser *p, Text *t, unsigned char c)
{
    if (t->tool) {
        if (t->tag || (!t->json.in_string && c == '<')) {
            if (c != close_tag[t->tag]) return "ERR_JSON";
            if (++t->tag == sizeof close_tag - 1) {
                if (!json_complete(&t->json)) return "ERR_JSON";
                tool_event(p, t);
                t->tag = 0;
                t->tool = false;
            }
            return NULL;
        }
        if (!utf8_byte(&t->utf8, c)) return "ERR_UTF8";
        JsonResult parsed = json_byte(&t->json, c);
        if (parsed == JSON_INVALID) return "ERR_JSON";
        if (parsed == JSON_MEMORY) return "ERR_RESOURCE";
        return NULL;
    }

    if (t->utf8.left || c >= 0x80) {
        if (t->tag && !text_ascii(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
        t->tag = 0;
        if (!utf8_byte(&t->utf8, c)) {
            if (!replacement(p, t)) return "ERR_RESOURCE";
            return c < 0x80 ? text_byte(p, t, c) : NULL;
        }
        t->rune[t->width++] = c;
        if (!t->utf8.left) {
            if (t->used + t->width > TEXT_BYTES) text_flush(p, t);
            if (!text_ascii(p, t, t->rune, t->width)) return "ERR_RESOURCE";
            t->width = 0;
        }
        return NULL;
    }

    if (c < 0x20) return "ERR_CONTROL";
    if (t->tags && c == open_tag[t->tag]) {
        if (++t->tag == sizeof open_tag - 1) {
            text_flush(p, t);
            json_start(&t->json, p->out != NULL);
            t->tool = true;
            t->tag = 0;
        }
        return NULL;
    }
    if (t->tag && !text_ascii(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
    t->tag = t->tags && c == '<' ? 1 : 0;
    if (!t->tag && !text_ascii(p, t, &c, 1)) return "ERR_RESOURCE";
    return NULL;
}

static const char *text_feed(Parser *p, Text *t, const unsigned char *data, size_t n)
{
    for (size_t i = 0; i < n; ++i) {
        const char *err = text_byte(p, t, data[i]);
        if (err) return err;
    }
    if (!t->tool) {
        if (t->utf8.left && !replacement(p, t)) return "ERR_RESOURCE";
        if (t->tag && !text_ascii(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
        t->tag = 0;
    }
    return NULL;
}

static const char *text_end(Parser *p, Text *t)
{
    if (t->utf8.left) return "ERR_UTF8";
    if (t->tool) return "ERR_TOOL_UNCLOSED";
    if (t->tag && !text_ascii(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
    t->tag = 0;
    text_flush(p, t);
    return NULL;
}

static void stream_free(Stream *s)
{
    if (!s) return;
    json_dispose(&s->text.json);
    free(s->text.piece);
    free(s);
}

static void fail(Parser *p, uint16_t id, const char *code)
{
    if (p->blocked[id]) return;
    p->failed = true;
    p->blocked[id] = 1;
    event(p, id, "error");
    if (p->out) fprintf(p->out, ",\"code\":\"%s\"", code);
    seal(p);
    stream_free(p->shared);
    p->shared = NULL;
}

static void value_end(Stream *s)
{
    s->stage = VALUE;
    s->streamed = false;
    while (s->depth) {
        if (--s->levels[s->depth - 1].remaining) break;
        --s->depth;
    }
}

static const char *string_end(Parser *p, Stream *s)
{
    const char *err = text_end(p, &s->text);
    if (!err) value_end(s);
    return err;
}

static bool push_context(const Stream *s)
{
    return s->value_push;
}

static void number_start(Stream *s)
{
    s->number = 0;
    s->has_sign = s->negative = s->digit = s->zero = s->question = false;
    s->stage = NUM;
}

static const char *value_start(Parser *p, Stream *s, unsigned char c)
{
    s->value_push = s->packet_push || (s->depth && s->levels[s->depth - 1].push);
    s->kind = c;
    switch (c) {
    case '+':
    case '-':
        marker(p, p->id, c == '+' ? "simple" : "simple_error");
        s->text.tags = push_context(s);
        s->stage = SIMPLE;
        return NULL;
    case ':': case '$': case '=': case '*': case '%': case '~': case '|': case '>':
        number_start(s);
        return NULL;
    default:
        return c == '\n' || c == '\r' ? "ERR_CRLF" : "ERR_TYPE";
    }
}

static const char *number_digit(Stream *s, unsigned char c)
{
    bool first = !s->has_sign && !s->digit && !s->question;
    bool integer = s->kind == ':';
    const char *err = integer ? "ERR_INTEGER" :
                      s->kind == ';' ? "ERR_CHUNK_LENGTH" : "ERR_LENGTH";
    if (first && c == '?' && s->kind == '$') {
        s->question = true;
        return NULL;
    }
    if (first && ((c == '-' && (integer || s->kind == '$' || s->kind == '*')) ||
                  (c == '+' && integer))) {
        s->has_sign = true;
        s->negative = c == '-';
        return NULL;
    }
    if (c < '0' || c > '9' || s->question || (!integer && s->zero)) return err;
    s->zero = !s->digit && c == '0';
    s->digit = true;
    unsigned n = c - '0';
    if (s->number > (UINT64_MAX - n) / 10) return err;
    s->number = s->number * 10 + n;
    return NULL;
}

static const char *container_start(Parser *p, Stream *s)
{
    uint64_t n = s->number, slots = n;
    const char *kind;
    if (s->depth == RESP_DEPTH) return "ERR_DEPTH";
    switch (s->kind) {
    case '*': kind = "array"; break;
    case '~': kind = "set"; break;
    case '>': kind = "push"; break;
    default:
        kind = s->kind == '%' ? "map" : "attribute";
        if (n > UINT64_MAX / 2) return "ERR_LENGTH";
        slots = n * 2 + (s->kind == '|');
        break;
    }
    unsigned_event(p, p->id, kind, "count", n);
    if (!slots) value_end(s);
    else {
        bool pushing = s->kind == '>' || push_context(s);
        s->levels[s->depth++] = (Level){slots, s->kind, pushing};
        s->stage = VALUE;
    }
    return NULL;
}

static const char *number_end(Parser *p, Stream *s)
{
    uint64_t n = s->number;
    if (s->question) {
        s->streamed = true;
        s->text.tags = true;
        marker(p, p->id, "streamed_bulk");
        s->stage = CHUNK;
        return NULL;
    }
    if (!s->digit) {
        if (s->kind == ';') return "ERR_CHUNK_LENGTH";
        return s->kind == ':' ? "ERR_INTEGER" : "ERR_LENGTH";
    }
    if (s->kind == ':') {
        if (n > (uint64_t)INT64_MAX + s->negative) return "ERR_INTEGER";
        event(p, p->id, "integer");
        if (p->out) fprintf(p->out, ",\"value\":%s%" PRIu64, s->negative && n ? "-" : "", n);
        seal(p);
        value_end(s);
        return NULL;
    }
    if (s->negative) {
        if (n != 1) return "ERR_LENGTH";
        marker(p, p->id, "null");
        value_end(s);
        return NULL;
    }
    if ((s->kind == ';' || s->kind == '$' || s->kind == '=') && n > BULK_BYTES)
        return "ERR_BULK_LIMIT";
    switch (s->kind) {
    case ';':
        if (!n) return string_end(p, s);
        break;
    case '$':
        unsigned_event(p, p->id, "bulk", "length", n);
        s->text.tags = push_context(s);
        break;
    case '=':
        if (n < 4) return "ERR_VERBATIM";
        s->fmt_size = 0;
        s->stage = FORMAT;
        s->left = n - 4;
        return NULL;
    default:
        return container_start(p, s);
    }
    s->left = n;
    s->stage = n ? BODY : BODY_CR;
    return NULL;
}

static void verbatim_start(Parser *p, Stream *s)
{
    event(p, p->id, "verbatim");
    if (p->out) {
        fputs(",\"format\":", p->out);
        write_string(p->out, s->format, 3);
        fprintf(p->out, ",\"length\":%" PRIu64, s->left);
    }
    seal(p);
    s->text.tags = push_context(s) || memcmp(s->format, "txt", 3) == 0;
    s->stage = s->left ? BODY : BODY_CR;
}

static const char *payload(Parser *p, Stream *s, const unsigned char *data, size_t n)
{
    while (n) {
        const char *err = NULL;
        size_t used = 1;
        unsigned char c = *data;
        switch (s->stage) {
        case VALUE:
            err = value_start(p, s, c);
            break;
        case SIMPLE: {
            const unsigned char *lf = memchr(data, '\n', n);
            const unsigned char *cr = memchr(data, '\r', lf ? (size_t)(lf - data) : n);
            used = cr ? (size_t)(cr - data) : lf ? (size_t)(lf - data) : n;
            err = text_feed(p, &s->text, data, used);
            if (!err && cr) {
                ++used;
                s->stage = SIMPLE_LF;
            } else if (!err && lf) {
                ++used;
                err = string_end(p, s);
            }
            break;
        }
        case SIMPLE_LF:
            err = c == '\n' ? string_end(p, s) : "ERR_CRLF";
            break;
        case NUM:
            if (c == '\r') s->stage = NUM_LF;
            else err = c == '\n' ? number_end(p, s) : number_digit(s, c);
            break;
        case NUM_LF:
            err = c == '\n' ? number_end(p, s) : "ERR_CRLF";
            break;
        case FORMAT:
            if (s->fmt_size < 3 ? c < 0x21 || c > 0x7e : c != ':') {
                err = "ERR_VERBATIM";
                break;
            }
            s->format[s->fmt_size++] = c;
            if (s->fmt_size == sizeof s->format) verbatim_start(p, s);
            break;
        case BODY:
            used = s->left < n ? (size_t)s->left : n;
            err = text_feed(p, &s->text, data, used);
            s->left -= used;
            if (!s->left) s->stage = BODY_CR;
            break;
        case BODY_CR:
            if (c == '\r') s->stage = BODY_LF;
            else err = "ERR_CRLF";
            break;
        case BODY_LF:
            if (c != '\n') err = "ERR_CRLF";
            else if (s->streamed) s->stage = CHUNK;
            else err = string_end(p, s);
            break;
        case CHUNK:
            if (c != ';') err = "ERR_CHUNK_LENGTH";
            else {
                s->kind = c;
                number_start(s);
            }
            break;
        }
        if (err) return err;
        data += used;
        n -= used;
    }
    return NULL;
}

static const char *incomplete(const Stream *s)
{
    if (!s || (s->stage == VALUE && !s->depth)) return NULL;
    if (s->stage == SIMPLE_LF || s->stage == NUM_LF || s->stage == BODY_LF)
        return "ERR_CRLF";
    if (s->text.tool) return "ERR_TOOL_UNCLOSED";
    if (s->streamed) return "ERR_CHUNK_END";
    if (s->stage == VALUE && s->depth) {
        const Level *top = &s->levels[s->depth - 1];
        if (top->kind == '|' && top->remaining == 1) return "ERR_ATTRIBUTE_TARGET";
    }
    return "ERR_TRUNCATED_RESP";
}

static void packet_end(Parser *p)
{
    if (p->flags & FIN) {
        if (!p->blocked[p->id]) {
            Stream *s = p->shared;
            const char *err = incomplete(s);
            if (err) fail(p, p->id, err);
            else {
                marker(p, p->id, "fin");
                stream_free(s);
                p->shared = NULL;
            }
        }
        p->blocked[p->id] = 0;
    }
}

Parser *parser_new(FILE *output)
{
    Parser *p = calloc(1, sizeof *p);
    if (p) p->out = output;
    return p;
}

static bool packet_start(Parser *p)
{
    const unsigned char *h = p->head;
    if (h[0] != 'R' || h[1] != 'S') {
        p->blocked[0] = 0;
        fail(p, 0, "ERR_MAGIC");
        p->stopped = true;
        return false;
    }
    p->flags = h[2];
    p->id = (uint16_t)((unsigned)h[4] << 8 | h[5]);
    p->remaining = (uint32_t)h[6] << 24 | (uint32_t)h[7] << 16 |
                   (uint32_t)h[8] << 8 | h[9];
    return true;
}

void parser_feed(Parser *p, const unsigned char *data, size_t n)
{
    while (n && !p->stopped) {
        if (n < HEADER) {
            uint16_t id = n >= 6 ? (uint16_t)((unsigned)data[4] << 8 | data[5]) : 0;
            fail(p, id, "ERR_TRUNCATED_FRAME");
            p->stopped = true;
            return;
        }
        memcpy(p->head, data, HEADER);
        data += HEADER;
        n -= HEADER;
        if (!packet_start(p)) return;
        size_t take = p->remaining;
        if (take > n) {
            fail(p, p->id, "ERR_TRUNCATED_FRAME");
            p->stopped = true;
            return;
        }
        if (take && !p->blocked[p->id]) {
            Stream *s = p->shared;
            if (!s) {
                s = calloc(1, sizeof *s);
                p->shared = s;
            }
            if (!s) fail(p, p->id, "ERR_RESOURCE");
            else {
                s->packet_push = (p->flags & PUSH) != 0;
                const char *err = payload(p, s, data, take);
                if (err) fail(p, p->id, err);
            }
        }
        if (p->shared && !(p->flags & FIN) && p->shared->stage == BODY_LF)
            p->shared->stage = BODY_CR;
        data += take;
        n -= take;
        packet_end(p);
    }
}

int parser_end(Parser *p)
{
    const char *err = incomplete(p->shared);
    if (err) fail(p, p->id, err);
    return p->failed;
}

uint64_t parser_events(const Parser *p)
{
    return p->events;
}

void parser_free(Parser *p)
{
    stream_free(p->shared);
    free(p);
}
