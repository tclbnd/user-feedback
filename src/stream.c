#include "stream.h"
#include "syntax.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

enum { STREAMS = 65536, HEADER = 10, FIN = 1, PUSH = 2,
       RESP_DEPTH = 64, TEXT_BYTES = 4096 };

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
    bool push, await_target;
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
    Stream *streams[STREAMS];
    unsigned char blocked[STREAMS];
    unsigned char head[HEADER];
    size_t head_used;
    bool in_body;
    uint16_t id;
    uint32_t remaining;
    unsigned char flags;
    bool failed, stopped, quiet;
};

static bool emitting(Parser *p)
{
    return p->out && !p->quiet;
}

static void event(Parser *p, uint16_t id, const char *type)
{
    ++p->events;
    if (emitting(p)) fprintf(p->out, "{\"stream\":%u,\"type\":\"%s\"", (unsigned)id, type);
}

static void seal(Parser *p)
{
    if (emitting(p)) fputs("}\n", p->out);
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
    if (emitting(p)) fprintf(p->out, ",\"%s\":%" PRIu64, key, value);
    seal(p);
}

static void text_event(Parser *p, const unsigned char *data, size_t n)
{
    event(p, p->id, "text");
    if (emitting(p)) {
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

static bool text_emit(Parser *p, Text *t, const unsigned char *data, size_t n)
{
    if (!n) return true;
    if (!t->piece) {
        t->piece = malloc(TEXT_BYTES);
        if (!t->piece) return false;
    }
    while (n) {
        size_t room = TEXT_BYTES - t->used;
        size_t take = room < n ? room : n;
        memcpy(t->piece + t->used, data, take);
        t->used += take;
        data += take;
        n -= take;
        if (t->used == TEXT_BYTES) text_flush(p, t);
    }
    return true;
}

static void text_reset(Text *t)
{
    t->used = 0;
    t->tag = 0;
    t->width = 0;
    t->tool = false;
    t->utf8 = (Utf8){0};
}

static void tool_event(Parser *p, Text *t)
{
    event(p, p->id, "tool_call");
    if (emitting(p)) {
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

static const char *tool_consume(Text *t, unsigned char c)
{
    if (!utf8_byte(&t->utf8, c)) return "ERR_UTF8";
    JsonResult parsed = json_byte(&t->json, c);
    if (parsed == JSON_INVALID) return "ERR_JSON";
    if (parsed == JSON_MEMORY) return "ERR_RESOURCE";
    return NULL;
}

static const char *tool_release(Text *t)
{
    for (size_t i = 0; i < t->tag; ++i) {
        const char *err = tool_consume(t, close_tag[i]);
        if (err) return err;
    }
    t->tag = 0;
    return NULL;
}

static const char *text_byte(Parser *p, Text *t, unsigned char c)
{
    if (t->tool) {
        if (t->tag) {
            if (c != close_tag[t->tag]) {
                const char *err = tool_release(t);
                if (err) return err;
                return tool_consume(t, c);
            }
            if (++t->tag == sizeof close_tag - 1) {
                if (!json_complete(&t->json)) return "ERR_JSON";
                tool_event(p, t);
                t->tag = 0;
                t->tool = false;
            }
            return NULL;
        }
        if (c == '<') {
            t->tag = 1;
            return NULL;
        }
        return tool_consume(t, c);
    }

    if (t->utf8.left || c >= 0x80) {
        if (t->tag && !text_emit(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
        t->tag = 0;
        if (!utf8_byte(&t->utf8, c)) return "ERR_UTF8";
        t->rune[t->width++] = c;
        if (!t->utf8.left) {
            if (t->used + t->width > TEXT_BYTES) text_flush(p, t);
            if (!text_emit(p, t, t->rune, t->width)) return "ERR_RESOURCE";
            t->width = 0;
        }
        return NULL;
    }

    if (c < 0x20) return "ERR_CONTROL";
    if (t->tags && c == open_tag[t->tag]) {
        if (++t->tag == sizeof open_tag - 1) {
            text_flush(p, t);
            json_start(&t->json, emitting(p));
            t->tool = true;
            t->tag = 0;
        }
        return NULL;
    }
    if (t->tag && !text_emit(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
    t->tag = t->tags && c == '<' ? 1 : 0;
    if (!t->tag && !text_emit(p, t, &c, 1)) return "ERR_RESOURCE";
    return NULL;
}

static const char *text_feed(Parser *p, Text *t, const unsigned char *data, size_t n)
{
    size_t i = 0;
    while (i < n) {
        /* Fast path: ordinary printable ASCII outside any marker/UTF-8 state.
         * Such bytes are simply buffered as text, so copy whole runs at once. */
        if (!t->tool && !t->tag && !t->utf8.left) {
            size_t start = i;
            while (i < n) {
                unsigned char c = data[i];
                if (c < 0x20 || c >= 0x80 || (t->tags && c == '<')) break;
                ++i;
            }
            if (i > start && !text_emit(p, t, data + start, i - start))
                return "ERR_RESOURCE";
            if (i == n) break;
        }
        const char *err = text_byte(p, t, data[i++]);
        if (err) return err;
    }
    return NULL;
}

static const char *text_end(Parser *p, Text *t)
{
    if (t->tool) return "ERR_TOOL_UNCLOSED";
    if (t->utf8.left) return "ERR_UTF8";
    if (t->tag && !text_emit(p, t, open_tag, t->tag)) return "ERR_RESOURCE";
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

static void block(Parser *p, uint16_t id, const char *code)
{
    if (p->blocked[id]) return;
    p->failed = true;
    p->blocked[id] = 1;
    event(p, id, "error");
    if (emitting(p)) fprintf(p->out, ",\"code\":\"%s\"", code);
    seal(p);
    stream_free(p->streams[id]);
    p->streams[id] = NULL;
}

static void value_end(Stream *s)
{
    s->stage = VALUE;
    s->streamed = false;
    while (s->depth) {
        Level *top = &s->levels[s->depth - 1];
        if (top->kind == '|') {
            if (top->await_target) {
                /* The decorated target completed: close the attribute frame. */
                top->await_target = false;
                --s->depth;
                continue;
            }
            if (--top->remaining) {
                /* Once only the target slot remains, wait for that value. */
                if (top->remaining == 1) top->await_target = true;
                break;
            }
            --s->depth;
            continue;
        }
        if (--top->remaining) break;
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
    if (s->depth && s->levels[s->depth - 1].await_target && c == '|')
        return "ERR_ATTRIBUTE_CHAIN";
    s->value_push = s->packet_push || (s->depth && s->levels[s->depth - 1].push);
    s->kind = c;
    switch (c) {
    case '+':
    case '-':
        marker(p, p->id, c == '+' ? "simple" : "simple_error");
        text_reset(&s->text);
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
    if (s->depth >= RESP_DEPTH) return "ERR_DEPTH";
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
    if (!slots) {
        value_end(s);
    } else if (s->kind == '|' && slots == 1) {
        /* An attribute with no pairs waits directly for its target. */
        bool pushing = push_context(s);
        s->levels[s->depth++] = (Level){slots, s->kind, pushing, true};
        s->stage = VALUE;
    } else {
        bool pushing = s->kind == '>' || push_context(s);
        s->levels[s->depth++] = (Level){slots, s->kind, pushing, false};
        s->stage = VALUE;
    }
    return NULL;
}

static const char *number_end(Parser *p, Stream *s)
{
    uint64_t n = s->number;
    if (s->question) {
        s->streamed = true;
        text_reset(&s->text);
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
        if (emitting(p)) fprintf(p->out, ",\"value\":%s%" PRIu64, s->negative && n ? "-" : "", n);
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
    switch (s->kind) {
    case ';':
        if (!n) return string_end(p, s);
        break;
    case '$':
        unsigned_event(p, p->id, "bulk", "length", n);
        text_reset(&s->text);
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
    if (emitting(p)) {
        fputs(",\"format\":", p->out);
        write_string(p->out, s->format, 3);
        fprintf(p->out, ",\"length\":%" PRIu64, s->left);
    }
    seal(p);
    text_reset(&s->text);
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
            const unsigned char *cr = memchr(data, '\r', n);
            const unsigned char *lf = memchr(data, '\n', n);
            if (lf && (!cr || lf < cr)) {
                used = (size_t)(lf - data);
                err = text_feed(p, &s->text, data, used);
                if (!err) err = "ERR_CRLF";
            } else if (cr) {
                used = (size_t)(cr - data);
                err = text_feed(p, &s->text, data, used);
                if (!err) {
                    ++used;
                    s->stage = SIMPLE_LF;
                }
            } else {
                used = n;
                err = text_feed(p, &s->text, data, n);
            }
            break;
        }
        case SIMPLE_LF:
            err = c == '\n' ? string_end(p, s) : "ERR_CRLF";
            break;
        case NUM:
            if (c == '\r') s->stage = NUM_LF;
            else if (c == '\n') err = "ERR_CRLF";
            else err = number_digit(s, c);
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
    if (s->text.utf8.left) return "ERR_UTF8";
    if (s->streamed) return "ERR_CHUNK_END";
    for (size_t i = 0; i < s->depth; ++i) {
        if (s->levels[i].await_target)
            return "ERR_ATTRIBUTE_TARGET";
    }
    return "ERR_TRUNCATED_RESP";
}

static void frame_end(Parser *p)
{
    p->in_body = false;
    p->head_used = 0;
    if (p->flags & FIN) {
        if (!p->blocked[p->id]) {
            Stream *s = p->streams[p->id];
            const char *err = incomplete(s);
            if (err) block(p, p->id, err);
            else {
                marker(p, p->id, "fin");
                stream_free(s);
                p->streams[p->id] = NULL;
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

void parser_set_quiet(Parser *p, bool quiet)
{
    p->quiet = quiet;
}

static bool header_ready(Parser *p)
{
    const unsigned char *h = p->head;
    p->head_used = 0;
    if (h[0] != 'R' || h[1] != 'S') {
        p->stopped = true;
        p->failed = true;
        event(p, 0, "error");
        if (emitting(p)) fputs(",\"code\":\"ERR_MAGIC\"", p->out);
        seal(p);
        return false;
    }
    p->flags = h[2];
    p->id = (uint16_t)((unsigned)h[4] << 8 | h[5]);
    p->remaining = (uint32_t)h[6] << 24 | (uint32_t)h[7] << 16 |
                   (uint32_t)h[8] << 8 | h[9];
    p->in_body = true;
    if (h[3] != 0) {
        block(p, p->id, "ERR_RESERVED");
        return true;
    }
    if (p->flags & ~(FIN | PUSH)) {
        block(p, p->id, "ERR_FLAGS");
        return true;
    }
    return true;
}

void parser_feed(Parser *p, const unsigned char *data, size_t n)
{
    while (n && !p->stopped) {
        if (!p->in_body) {
            size_t need = HEADER - p->head_used;
            size_t take = need < n ? need : n;
            memcpy(p->head + p->head_used, data, take);
            p->head_used += take;
            data += take;
            n -= take;
            if (p->head_used < HEADER) return;
            if (!header_ready(p)) return;
            continue;
        }

        size_t take = p->remaining < n ? (size_t)p->remaining : n;
        if (take && !p->blocked[p->id]) {
            Stream *s = p->streams[p->id];
            if (!s) {
                s = calloc(1, sizeof *s);
                p->streams[p->id] = s;
            }
            if (!s) {
                block(p, p->id, "ERR_RESOURCE");
            } else {
                s->packet_push = (p->flags & PUSH) != 0;
                const char *err = payload(p, s, data, take);
                if (err) block(p, p->id, err);
            }
        }
        data += take;
        n -= take;
        p->remaining -= (uint32_t)take;
        if (p->remaining) return;
        frame_end(p);
    }
}
int parser_end(Parser *p)
{
    if (!p->stopped && (p->in_body || p->head_used)) {
        uint16_t id = 0;
        if (p->head_used >= 6)
            id = (uint16_t)((unsigned)p->head[4] << 8 | p->head[5]);
        else if (p->in_body)
            id = p->id;
        block(p, id, "ERR_TRUNCATED_FRAME");
    }
    for (unsigned id = 0; id < STREAMS; ++id) {
        if (p->streams[id] && !p->blocked[id]) {
            const char *err = incomplete(p->streams[id]);
            if (err) block(p, (uint16_t)id, err);
        }
    }
    return p->failed;
}

uint64_t parser_events(const Parser *p)
{
    return p->events;
}

void parser_free(Parser *p)
{
    if (!p) return;
    for (unsigned id = 0; id < STREAMS; ++id) stream_free(p->streams[id]);
    free(p);
}
