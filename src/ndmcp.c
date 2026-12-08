#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum {
    CHANNELS = 65536, WIRE_HEADER = 10, HEADER_LIMIT = 8192,
    BODY_LIMIT = 1024, BLOCK_LIMIT = 65536, ATTR_LIMIT = 64, TAG_LIMIT = 512
};

static const uint64_t fnv_basis = UINT64_C(14695981039346656037);
static const uint64_t fnv_prime = UINT64_C(1099511628211);
static const char opening[] = "<artifact";
static const char closing[] = "</artifact>";

typedef struct {
    unsigned char *data;
    size_t size, capacity;
} Buffer;

typedef struct {
    const unsigned char *begin, *end;
} Span;

typedef struct {
    Buffer body, text;
    size_t received, length, header_bytes, line_size;
    bool has_length, has_type, after_cr, in_body;
    unsigned char line[HEADER_LIMIT];

    bool in_artifact, escaped, attributes;
    bool cuts[BODY_LIMIT];
    char tag[TAG_LIMIT], id[ATTR_LIMIT + 1], kind[ATTR_LIMIT + 1];
    size_t tag_size;
    uint64_t artifact_hash, artifact_bytes;
} Channel;

typedef struct {
    uint64_t input_bytes, packets, frames, text, artifact, rpc, eof, errors;
} Stats;

typedef struct {
    Channel *shared;
    unsigned shared_id;
    unsigned char *transport, *messages;
    size_t transport_used, messages_used;
    bool muted[CHANNELS];
    unsigned char header[WIRE_HEADER];
    size_t header_size;
    uint32_t remaining;
    unsigned id;
    bool fin, skip, stopped;
    Stats stats;
} Stream;

typedef struct {
    const unsigned char *pos, *end;
} Json;

typedef struct {
    Span type, text, method, params;
} Fields;

typedef struct {
    size_t block, ceiling;
    uint64_t seed;
} ReadSize;

static void *allocate(size_t size)
{
    void *ptr = calloc(1, size);
    if (!ptr) {
        fputs("allocation failed\n", stderr);
        exit(2);
    }
    return ptr;
}

static void append(Buffer *buf, const unsigned char *data, size_t size)
{
    if (!size)
        return;
    if (size > SIZE_MAX - buf->size) {
        fputs("input size exceeds address space\n", stderr);
        exit(2);
    }
    size_t need = buf->size + size;
    if (need > buf->capacity) {
        size_t capacity = buf->capacity <= SIZE_MAX / 2 ? buf->capacity * 2 : need;
        if (capacity < need)
            capacity = need < 256 ? 256 : need;
        unsigned char *grown = realloc(buf->data, capacity);
        if (!grown) {
            fputs("allocation failed\n", stderr);
            exit(2);
        }
        buf->capacity = capacity;
        buf->data = grown;
    }
    memcpy(buf->data + buf->size, data, size);
    buf->size = need;
}

static uint64_t hash_bytes(uint64_t hash, const unsigned char *p, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        hash = (hash ^ p[i]) * fnv_prime;
    return hash;
}

static bool white(unsigned char ch)
{
    return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n';
}

static const unsigned char *string_run(const unsigned char *p, const unsigned char *end,
                                       bool need_utf8)
{
    while (p < end && *p >= 0x20 && *p != '"' && *p != '\\' && (!need_utf8 || *p < 128))
        ++p;
    return p;
}

static void quoted(const unsigned char *p, size_t size)
{
    putchar('"');
    for (size_t i = 0; i < size; ++i) {
        if (p[i] == '"' || p[i] == '\\')
            fprintf(stdout, "\\%c", (int)p[i]);
        else if (p[i] < 0x20)
            fprintf(stdout, "\\u%04x", (unsigned)p[i]);
        else
            fprintf(stdout, "%.*s", 1, (const char *)p + i);
    }
    putchar('"');
}

static void report_error(Stream *s, unsigned id, const char *code)
{
    printf("{\"chan\":%u,\"type\":\"error\",\"code\":\"%s\"}\n", id, code);
    ++s->stats.errors;
}

static void emit_text(Stream *s, unsigned id, Channel *c)
{
    if (!c->text.size)
        return;
    printf("{\"chan\":%u,\"type\":\"text\",\"text\":", id);
    quoted(c->text.data, c->text.size);
    puts("}");
    c->text.size = 0;
    ++s->stats.text;
}

static void append_text(Channel *c, const unsigned char *p, size_t n)
{
    if (c->in_artifact) {
        c->artifact_hash = hash_bytes(c->artifact_hash, p, n);
        c->artifact_bytes += n;
    } else {
        append(&c->text, p, n);
    }
}

static bool attr_char(unsigned char ch)
{
    return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z')
        || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-' || ch == '.';
}

static bool horizontal(unsigned char ch)
{
    return ch == ' ' || ch == '\t';
}

static bool read_attributes(Channel *c)
{
    const char *p = c->tag + sizeof(opening) - 1;
    const char *end = c->tag + c->tag_size - 1;
    c->id[0] = c->kind[0] = '\0';
    while (p < end) {
        if (!horizontal((unsigned char)*p))
            return false;
        do {
            ++p;
        } while (p < end && horizontal((unsigned char)*p));
        if (p == end)
            break;
        const char *name = p;
        while (p < end && attr_char((unsigned char)*p))
            ++p;
        size_t name_size = (size_t)(p - name);
        char *value = NULL;
        if (name_size == 2 && !memcmp(name, "id", 2))
            value = c->id;
        if (name_size == 4 && !memcmp(name, "kind", 4))
            value = c->kind;
        if (!value || *value)
            return false;
        while (p < end && horizontal((unsigned char)*p))
            ++p;
        if (p == end || *p++ != '=')
            return false;
        while (p < end && horizontal((unsigned char)*p))
            ++p;
        if (p == end || *p++ != '"')
            return false;
        const char *start = p;
        while (p < end && attr_char((unsigned char)*p))
            ++p;
        size_t size = (size_t)(p - start);
        if (!size || size > ATTR_LIMIT || p == end || *p++ != '"')
            return false;
        memcpy(value, start, size);
        value[size] = '\0';
    }
    return c->id[0] && c->kind[0];
}

static void emit_artifact(Stream *s, unsigned id, Channel *c)
{
    printf("{\"chan\":%u,\"type\":\"artifact\",\"id\":\"%s\",\"kind\":\"%s\","
           "\"bytes\":%" PRIu64 ",\"hash\":\"%016" PRIx64 "\"}\n",
           id, c->id, c->kind, c->artifact_bytes, c->artifact_hash);
    ++s->stats.artifact;
    c->in_artifact = false;
}

static bool scan_delta(Stream *s, unsigned id, Channel *c, const unsigned char *p, size_t n)
{
    const unsigned char *end = p + n;
    while (p < end) {
        unsigned char ch = *p;
        if (c->attributes) {
            if (c->tag_size == sizeof(c->tag))
                return false;
            c->tag[c->tag_size++] = (char)ch;
            ++p;
            if (ch == '>') {
                if (!read_attributes(c))
                    return false;
                emit_text(s, id, c);
                c->attributes = false;
                c->tag_size = 0;
                c->in_artifact = true;
                c->artifact_bytes = 0;
                c->artifact_hash = fnv_basis;
            }
        } else if (c->tag_size) {
            size_t size = c->tag_size;
            if (size == sizeof(opening) - 1 && !memcmp(c->tag, opening, size)
                && (horizontal(ch) || ch == '>' || ch == '/')) {
                if (c->in_artifact || !horizontal(ch))
                    return false;
                c->attributes = true;
                continue;
            }
            bool more_open = size < sizeof(opening) - 1 && (unsigned char)opening[size] == ch
                          && !memcmp(c->tag, opening, size);
            bool more_close = size < sizeof(closing) - 1 && (unsigned char)closing[size] == ch
                           && !memcmp(c->tag, closing, size);
            if (more_open || more_close) {
                c->tag[c->tag_size++] = (char)ch;
                ++p;
                if (c->tag_size == sizeof(closing) - 1) {
                    if (!c->in_artifact)
                        return false;
                    emit_artifact(s, id, c);
                    c->tag_size = 0;
                }
            } else {
                append_text(c, (const unsigned char *)c->tag, c->tag_size);
                c->tag_size = 0;
            }
        } else if (c->escaped) {
            c->escaped = false;
            if (ch != '<' && ch != '\\') {
                append_text(c, (const unsigned char *)"\\", 1);
                continue;
            }
            append_text(c, p++, 1);
        } else if (ch == '<') {
            c->tag[c->tag_size++] = (char)ch;
            ++p;
        } else if (ch == '\\') {
            c->escaped = true;
            ++p;
        } else {
            append_text(c, p++, 1);
        }
    }
    if (c->tag_size && !c->attributes) {
        append_text(c, (const unsigned char *)c->tag, c->tag_size);
        c->tag_size = 0;
    }
    return true;
}

static void space(Json *j)
{
    while (j->pos < j->end && white(*j->pos))
        ++j->pos;
}

static bool eat(Json *j, unsigned char ch)
{
    if (j->pos == j->end || *j->pos != ch)
        return false;
    ++j->pos;
    return true;
}

static unsigned utf8_width(const unsigned char *p, const unsigned char *end)
{
    unsigned char byte = *p;
    unsigned width = byte < 0xc2 ? 0 : byte < 0xe0 ? 2 : byte < 0xf0 ? 3 : byte < 0xf5 ? 4 : 0;
    if (!width || (size_t)(end - p) < width)
        return 0;
    if ((byte == 0xe0 && p[1] < 0xa0) || (byte == 0xed && p[1] >= 0xa0)
        || (byte == 0xf0 && p[1] < 0x90) || (byte == 0xf4 && p[1] >= 0x90))
        return 0;
    for (unsigned i = 1; i < width; ++i)
        if ((p[i] & 0xc0) != 0x80)
            return 0;
    return width;
}

static bool hex4(Json *j, uint32_t *value)
{
    if ((size_t)(j->end - j->pos) < 4)
        return false;
    *value = 0;
    for (unsigned i = 0; i < 4; ++i) {
        unsigned char ch = *j->pos++;
        unsigned digit;
        if (ch >= '0' && ch <= '9')
            digit = ch - '0';
        else if ((ch | 32) >= 'a' && (ch | 32) <= 'f')
            digit = (ch | 32) - 'a' + 10;
        else
            return false;
        *value = *value * 16 + digit;
    }
    return true;
}

static bool escape(Json *j, uint32_t *value)
{
    if (j->pos == j->end)
        return false;
    unsigned char ch = *j->pos++;
    const char escapes[] = "\"\\/bfnrt";
    const char values[] = "\"\\/\b\f\n\r\t";
    const char *match = ch ? strchr(escapes, ch) : NULL;
    if (match) {
        *value = (unsigned char)values[match - escapes];
        return true;
    }
    if (ch != 'u' || !hex4(j, value))
        return false;
    if (*value >= 0xd800 && *value <= 0xdbff) {
        Json next = *j;
        uint32_t tail;
        if (eat(&next, '\\') && eat(&next, 'u') && hex4(&next, &tail)
            && tail >= 0xdc00 && tail <= 0xdfff) {
            *j = next;
            *value = 0x10000 + ((*value - 0xd800) << 10) + tail - 0xdc00;
        }
    }
    if (*value >= 0xd800 && *value <= 0xdfff)
        *value = 0xfffd;
    return true;
}

static void utf8_append(Buffer *buf, uint32_t cp)
{
    unsigned char bytes[4];
    unsigned count;
    if (cp < 0x80) {
        bytes[0] = (unsigned char)cp;
        count = 1;
    } else if (cp < 0x800) {
        bytes[0] = 0xc0 | (unsigned char)(cp >> 6);
        count = 2;
    } else if (cp < 0x10000) {
        bytes[0] = 0xe0 | (unsigned char)(cp >> 12);
        count = 3;
    } else {
        bytes[0] = 0xf0 | (unsigned char)(cp >> 18);
        count = 4;
    }
    for (unsigned i = count - 1; i > 0; --i) {
        bytes[i] = 0x80 | (cp & 0x3f);
        cp >>= 6;
    }
    append(buf, bytes, count);
}

static bool string(Json *j, Buffer *decoded)
{
    if (!eat(j, '"'))
        return false;
    while (j->pos < j->end) {
        const unsigned char *start = j->pos;
        j->pos = string_run(start, j->end, true);
        if (decoded)
            append(decoded, start, (size_t)(j->pos - start));
        if (j->pos == j->end)
            return false;
        unsigned char ch = *j->pos;
        if (ch == '"') {
            ++j->pos;
            return true;
        }
        if (ch == '\\') {
            ++j->pos;
            uint32_t cp;
            if (!escape(j, &cp))
                return false;
            if (decoded)
                utf8_append(decoded, cp);
        } else {
            unsigned width = utf8_width(j->pos, j->end);
            if (!width) {
                if (ch < 0x20)
                    return false;
                if (decoded)
                    utf8_append(decoded, 0xfffd);
                ++j->pos;
                continue;
            }
            if (decoded)
                append(decoded, j->pos, width);
            j->pos += width;
        }
    }
    return false;
}

static bool digit(Json *j)
{
    return j->pos < j->end && *j->pos >= '0' && *j->pos <= '9';
}

static bool number(Json *j)
{
    eat(j, '-');
    if (!eat(j, '0')) {
        if (!digit(j))
            return false;
        do {
            ++j->pos;
        } while (digit(j));
    }
    if (eat(j, '.')) {
        if (!digit(j))
            return false;
        do {
            ++j->pos;
        } while (digit(j));
    }
    if (eat(j, 'e') || eat(j, 'E')) {
        if (!eat(j, '+'))
            eat(j, '-');
        if (!digit(j))
            return false;
        do {
            ++j->pos;
        } while (digit(j));
    }
    return true;
}

static bool literal(Json *j, const char *word, size_t size)
{
    if ((size_t)(j->end - j->pos) < size || memcmp(j->pos, word, size))
        return false;
    j->pos += size;
    return true;
}

static bool value(Json *j, unsigned depth);

static bool container(Json *j, unsigned depth, bool object)
{
    if (depth > 128)
        return false;
    unsigned char end = object ? '}' : ']';
    ++j->pos;
    space(j);
    if (eat(j, end))
        return true;
    do {
        space(j);
        if (object) {
            if (!string(j, NULL))
                return false;
            space(j);
            if (!eat(j, ':'))
                return false;
            space(j);
        }
        if (!value(j, depth + 1))
            return false;
        space(j);
        if (eat(j, end))
            return true;
    } while (eat(j, ','));
    return false;
}

static bool value(Json *j, unsigned depth)
{
    if (j->pos == j->end)
        return false;
    switch (*j->pos) {
    case '{': return container(j, depth, true);
    case '[': return container(j, depth, false);
    case '"': return string(j, NULL);
    case 't': return literal(j, "true", 4);
    case 'f': return literal(j, "false", 5);
    case 'n': return literal(j, "null", 4);
    default: return number(j);
    }
}

static bool equals(const unsigned char *p, size_t n, const char *str)
{
    return strlen(str) == n && !memcmp(p, str, n);
}

static Span *field(Fields *fields, const unsigned char *p, size_t size)
{
    if (equals(p, size, "type"))
        return &fields->type;
    if (equals(p, size, "text"))
        return &fields->text;
    if (equals(p, size, "method"))
        return &fields->method;
    if (equals(p, size, "params"))
        return &fields->params;
    return NULL;
}

static Span *root_key(Fields *fields, Span key)
{
    const unsigned char *p = key.begin + 1;
    size_t size = (size_t)(key.end - p - 1);
    if (!memchr(p, '\\', size))
        return field(fields, p, size);
    Json json = { key.begin, key.end };
    Buffer decoded = {0};
    string(&json, &decoded);
    Span *result = decoded.size ? field(fields, decoded.data, decoded.size) : NULL;
    free(decoded.data);
    return result;
}

static bool document(Json *j, Fields *fields)
{
    space(j);
    if (!eat(j, '{'))
        return false;
    do {
        space(j);
        Span key = { j->pos, NULL };
        if (!string(j, NULL))
            return false;
        key.end = j->pos;
        Span *slot = root_key(fields, key);
        space(j);
        if (!eat(j, ':'))
            return false;
        space(j);
        const unsigned char *start = j->pos;
        if (!value(j, 2))
            return false;
        if (slot) {
            if (slot->begin)
                return false;
            *slot = (Span){ start, j->pos };
        }
        space(j);
        if (eat(j, '}')) {
            space(j);
            return true;
        }
    } while (eat(j, ','));
    return false;
}

static uint64_t params_hash(Span span)
{
    if (!span.begin)
        return hash_bytes(fnv_basis, (const unsigned char *)"null", 4);
    uint64_t hash = fnv_basis;
    const unsigned char *p = span.begin;
    while (p < span.end) {
        if (white(*p)) {
            ++p;
        } else if (*p == '"') {
            const unsigned char *start = p++;
            p = string_run(p, span.end, false);
            while (*p == '\\')
                p = string_run(p + 2, span.end, false);
            ++p;
            hash = hash_bytes(hash, start, (size_t)(p - start));
        } else {
            hash = (hash ^ *p++) * fnv_prime;
        }
    }
    return hash;
}

static Span string_content(Span span, Buffer *decoded)
{
    Json j = { span.begin, span.end };
    string(&j, decoded);
    const unsigned char *p = decoded->size ? decoded->data : (const unsigned char *)"";
    return (Span){ p, p + decoded->size };
}

/* Assemble the text view in the same slices used by the packet reader. */
static Span text_content(Span span, Buffer *decoded, const unsigned char *body,
                         const bool *cuts)
{
    Json j = { span.begin + 1, span.end - 1 };
    while (j.pos < j.end) {
        if (eat(&j, '\\')) {
            uint32_t cp;
            if (!escape(&j, &cp))
                break;
            utf8_append(decoded, cp);
        } else if (*j.pos < 128) {
            append(decoded, j.pos++, 1);
        } else {
            unsigned width = utf8_width(j.pos, j.end);
            bool split = !width;
            for (unsigned i = 1; i < width; ++i)
                split |= cuts[(size_t)(j.pos - body) + i];
            if (split)
                utf8_append(decoded, 0xfffd);
            else
                append(decoded, j.pos, width);
            j.pos += width ? width : 1;
        }
    }
    const unsigned char *p = decoded->size ? decoded->data : (const unsigned char *)"";
    return (Span){ p, p + decoded->size };
}

static const char *dispatch(Stream *s, unsigned id, Channel *c,
                            const unsigned char *body, size_t length)
{
    unsigned char *stored = s->messages + s->messages_used;
    memcpy(stored, body, length);
    s->messages_used += length;
    body = stored;
    Json j = { body, body + length };
    Fields fields = {0};
    if (!document(&j, &fields) || !fields.type.begin || *fields.type.begin != '"')
        return "ERR_JSON";
    Buffer type = {0};
    Span what = string_content(fields.type, &type);
    size_t size = (size_t)(what.end - what.begin);
    bool delta = equals(what.begin, size, "delta");
    bool rpc = equals(what.begin, size, "rpc");
    free(type.data);
    if (delta && fields.text.begin && *fields.text.begin == '"') {
        Buffer decoded = {0};
        Span text = text_content(fields.text, &decoded, body, c->cuts);
        bool valid = scan_delta(s, id, c, text.begin, (size_t)(text.end - text.begin));
        free(decoded.data);
        if (!valid)
            return "ERR_ARTIFACT";
        emit_text(s, id, c);
    } else if (rpc && (!fields.method.begin || *fields.method.begin == '"')) {
        Buffer decoded = {0};
        Span method = { (const unsigned char *)"", NULL };
        method.end = method.begin;
        if (fields.method.begin)
            method = string_content(fields.method, &decoded);
        printf("{\"chan\":%u,\"type\":\"rpc\",\"method\":", id);
        quoted(method.begin, (size_t)(method.end - method.begin));
        printf(",\"params_hash\":\"%016" PRIx64 "\"}\n", params_hash(fields.params));
        free(decoded.data);
        ++s->stats.rpc;
    } else {
        return "ERR_JSON";
    }
    ++s->stats.frames;
    return NULL;
}

static unsigned char lowercase(unsigned char ch)
{
    return ch >= 'A' && ch <= 'Z' ? (unsigned char)(ch + ('a' - 'A')) : ch;
}

static bool folded(Span span, const char *name)
{
    if ((size_t)(span.end - span.begin) != strlen(name))
        return false;
    for (const unsigned char *p = span.begin; p < span.end; ++p, ++name)
        if (lowercase(*p) != (unsigned char)*name)
            return false;
    return true;
}

static bool header_token(unsigned char ch)
{
    return (ch >= '0' && ch <= '9') || (lowercase(ch) >= 'a' && lowercase(ch) <= 'z')
        || (ch && strchr("!#$%&'*+-.^`_|~", ch) != NULL);
}

static const char *header_field(Channel *c)
{
    const unsigned char *p = c->line, *end = p + c->line_size;
    while (p < end && header_token(*p))
        ++p;
    if (p == c->line || p == end || *p != ':')
        return "ERR_HEADER";
    Span name = { c->line, p++ };
    while (p < end && horizontal(*p))
        ++p;
    while (end > p && horizontal(end[-1]))
        --end;
    if (folded(name, "content-length")) {
        if (p == end || (*p == '0' && end - p > 1))
            return "ERR_LENGTH";
        size_t n = 0;
        for (; p < end; ++p) {
            if (*p < '0' || *p > '9' || n > (SIZE_MAX - (*p - '0')) / 10)
                return "ERR_LENGTH";
            n = 10 * n + (*p - '0');
        }
        if (n > BODY_LIMIT)
            return "ERR_BODY_LIMIT";
        c->length = n;
        c->has_length = true;
    } else if (folded(name, "content-type")) {
        if (c->has_type || !folded((Span){ p, end }, "application/json; charset=utf-8"))
            return "ERR_HEADER";
        c->has_type = true;
    }
    return NULL;
}

static const char *feed_inner(Stream *s, unsigned id, Channel *c,
                              const unsigned char *p, size_t size)
{
    const unsigned char *end = p + size;
    while (p < end || (c->in_body && !c->length)) {
        if (c->in_body) {
            size_t available = (size_t)(end - p);
            size_t remaining = c->length - c->received;
            if (!c->received && remaining <= available) {
                const char *error = dispatch(s, id, c, p, remaining);
                if (error)
                    return error;
                p += remaining;
            } else {
                size_t take = available < remaining ? available : remaining;
                if (take && c->received)
                    c->cuts[c->received] = true;
                append(&c->body, p, take);
                p += take;
                c->received += take;
                if (c->received < c->length)
                    break;
                const char *error = dispatch(s, id, c, c->body.data, c->length);
                if (error)
                    return error;
                c->body.size = 0;
            }
            if (c->received)
                memset(c->cuts, 0, sizeof(c->cuts));
            c->in_body = c->has_length = c->has_type = false;
            c->header_bytes = c->received = 0;
            continue;
        }
        unsigned char ch = *p++;
        if (++c->header_bytes > HEADER_LIMIT)
            return "ERR_HEADER";
        if (c->after_cr || ch == '\n') {
            if (ch != '\n')
                return "ERR_HEADER";
            c->after_cr = false;
            if (c->line_size) {
                const char *error = header_field(c);
                if (error)
                    return error;
                c->line_size = 0;
            } else if (c->has_length) {
                c->in_body = true;
            } else {
                return "ERR_LENGTH";
            }
        } else if (ch == '\r') {
            c->after_cr = true;
        } else if ((ch < 0x20 && ch != '\t') || ch >= 0x7f) {
            return "ERR_HEADER";
        } else {
            c->line[c->line_size++] = ch;
        }
    }
    return NULL;
}

static void release_channel(Stream *s)
{
    Channel *c = s->shared;
    if (c) {
        free(c->body.data);
        free(c->text.data);
        free(c);
        s->shared = NULL;
    }
}

static void finish_channel(Stream *s, unsigned id, bool fin)
{
    Channel *c = s->shared;
    if (c && c->header_bytes) {
        report_error(s, id, "ERR_INNER_TRUNCATED");
    } else if (c && (c->in_artifact || c->attributes)) {
        report_error(s, id, "ERR_ARTIFACT");
    } else {
        if (c) {
            append_text(c, (const unsigned char *)c->tag, c->tag_size);
            if (c->escaped)
                append_text(c, (const unsigned char *)"\\", 1);
            emit_text(s, id, c);
        }
        if (fin) {
            printf("{\"chan\":%u,\"type\":\"eof\"}\n", id);
            ++s->stats.eof;
        }
    }
    release_channel(s);
}

static void packet_start(Stream *s)
{
    const unsigned char *h = s->header;
    s->id = ((unsigned)h[4] << 8) | h[5];
    if (h[0] != 'M' || h[1] != 'C') {
        report_error(s, s->id, "ERR_MAGIC");
        s->stopped = true;
        return;
    }
    s->remaining = ((uint32_t)h[6] << 24) | ((uint32_t)h[7] << 16)
                 | ((uint32_t)h[8] << 8) | h[9];
    s->fin = (h[2] & 1) != 0;
    s->skip = s->muted[s->id];
}

static void packet_done(Stream *s)
{
    ++s->stats.packets;
    s->header_size = 0;
    if (s->fin) {
        if (!s->muted[s->id])
            finish_channel(s, s->id, true);
        s->muted[s->id] = false;
    }
}

static void feed_wire(Stream *s, const unsigned char *p, size_t size)
{
    const unsigned char *end = p + size;
    while (p < end && !s->stopped) {
        if (s->header_size < WIRE_HEADER) {
            size_t take = WIRE_HEADER - s->header_size;
            if (take > (size_t)(end - p))
                take = (size_t)(end - p);
            memcpy(s->header + s->header_size, p, take);
            p += take;
            s->header_size += take;
            if (s->header_size < WIRE_HEADER)
                break;
            packet_start(s);
            if (s->stopped)
                break;
        }
        size_t take = (size_t)(end - p);
        if (take > s->remaining)
            take = s->remaining;
        if (take && !s->skip) {
            unsigned char *stored = s->transport + s->transport_used;
            memcpy(stored, p, take);
            s->transport_used += take;
            Channel *c = s->shared;
            if (!c) {
                c = allocate(sizeof(*c));
                s->shared = c;
            }
            s->shared_id = s->id;
            const char *error = feed_inner(s, s->id, c, stored, take);
            if (error) {
                report_error(s, s->id, error);
                release_channel(s);
                s->skip = s->muted[s->id] = true;
            }
        }
        p += take;
        s->remaining -= (uint32_t)take;
        if (!s->remaining)
            packet_done(s);
    }
}

static void finish_wire(Stream *s)
{
    if (!s->stopped && s->header_size) {
        unsigned id = s->header_size >= 6 ? ((unsigned)s->header[4] << 8) | s->header[5] : 0;
        report_error(s, id, "ERR_OUTER_TRUNCATED");
        s->stopped = true;
    }
    if (s->stopped)
        release_channel(s);
    else if (s->shared)
        finish_channel(s, s->shared_id, false);
}

static bool decimal(const char **p, uint64_t *n)
{
    const char *cur = *p;
    *n = 0;
    if (*cur < '0' || *cur > '9')
        return false;
    do {
        unsigned next = (unsigned)(*cur++ - '0');
        if (*n > (UINT64_MAX - next) / 10)
            return false;
        *n = *n * 10 + next;
    } while (*cur >= '0' && *cur <= '9');
    *p = cur;
    return true;
}

static bool read_spec(ReadSize *r, const char *spec)
{
    uint64_t limit;
    if (!strncmp(spec, "rand:", 5)) {
        spec += 5;
        if (!decimal(&spec, &r->seed) || *spec != ':')
            return false;
        ++spec;
        if (!decimal(&spec, &limit) || *spec || !limit || limit > BLOCK_LIMIT)
            return false;
        r->ceiling = (size_t)limit;
    } else {
        if (!decimal(&spec, &limit) || *spec || !limit || limit > BLOCK_LIMIT)
            return false;
        r->block = (size_t)limit;
        r->ceiling = 0;
    }
    return true;
}

static size_t read_size(ReadSize *r)
{
    if (!r->ceiling)
        return r->block;
    r->seed = r->seed * UINT64_C(6364136223846793005) + 1;
    return 1 + (size_t)((r->seed >> 32) % r->ceiling);
}

static double seconds_since(struct timespec start)
{
    struct timespec end;
    clock_gettime(CLOCK_MONOTONIC, &end);
    return (double)(end.tv_sec - start.tv_sec) + (end.tv_nsec - start.tv_nsec) / 1e9;
}

static void print_stats(Stats st, double seconds)
{
    struct rusage usage = {0};
    getrusage(RUSAGE_SELF, &usage);
    uint64_t peak = (uint64_t)usage.ru_maxrss;
#ifndef __APPLE__
    peak *= 1024;
#endif
    fprintf(stderr, "{\"seconds\":%.9f,\"max_rss\":%" PRIu64 ","
            "\"input_bytes\":%" PRIu64 ",\"packets\":%" PRIu64 ",\"frames\":%" PRIu64 ","
            "\"text\":%" PRIu64 ",\"artifact\":%" PRIu64 ",\"rpc\":%" PRIu64 ","
            "\"eof\":%" PRIu64 ",\"errors\":%" PRIu64 "}\n",
            seconds, peak, st.input_bytes, st.packets, st.frames, st.text, st.artifact,
            st.rpc, st.eof, st.errors);
}

static bool process_input(Stream *s, int fd, ReadSize sizes, bool chunked)
{
    unsigned char input[BLOCK_LIMIT];
    Buffer archive = {0}, blocks = {0};
    bool ok = true;
    for (;;) {
        ssize_t got = read(fd, input, read_size(&sizes));
        if (got < 0 && errno == EINTR)
            continue;
        if (got < 0) {
            ok = false;
            break;
        }
        if (!got)
            break;
        append(&archive, input, (size_t)got);
        if (chunked) {
            uint32_t size = (uint32_t)got;
            append(&blocks, (const unsigned char *)&size, sizeof(size));
        }
    }
    if (ok && archive.size) {
        s->stats.input_bytes = archive.size;
        s->transport = allocate(archive.size);
        s->messages = allocate(archive.size);
        if (chunked) {
            size_t pos = 0;
            for (size_t i = 0; i < blocks.size && !s->stopped; i += sizeof(uint32_t)) {
                uint32_t size;
                memcpy(&size, blocks.data + i, sizeof(size));
                feed_wire(s, archive.data + pos, size);
                pos += size;
                if (!s->stopped && s->shared && s->shared->header_bytes
                    && !s->shared->in_body && pos < archive.size) {
                    report_error(s, s->shared_id, "ERR_INNER_TRUNCATED");
                    s->stopped = true;
                }
            }
        } else {
            feed_wire(s, archive.data, archive.size);
        }
        free(s->messages);
        free(s->transport);
    }
    free(blocks.data);
    free(archive.data);
    return ok;
}

int main(int argc, char **argv)
{
    const char *path = NULL;
    bool stats = false, chunked = false;
    ReadSize sizes = { BLOCK_LIMIT, 0, 0 };
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--stats")) {
            stats = true;
        } else if (!strcmp(argv[i], "--chunk-spec")) {
            if (++i == argc || !read_spec(&sizes, argv[i]))
                goto usage;
            chunked = true;
        } else if (!path && (argv[i][0] != '-' || !strcmp(argv[i], "-"))) {
            path = argv[i];
        } else {
            goto usage;
        }
    }

    int fd = path && strcmp(path, "-") ? open(path, O_RDONLY) : STDIN_FILENO;
    if (fd < 0) {
        perror(path);
        return 2;
    }
    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    Stream *s = allocate(sizeof(*s));
    bool io_ok = process_input(s, fd, sizes, chunked);
    if (!io_ok)
        perror("read");
    if (fd != STDIN_FILENO)
        close(fd);
    s->stopped |= !io_ok;
    finish_wire(s);
    if (fflush(stdout) == EOF || ferror(stdout)) {
        perror("stdout");
        io_ok = false;
    }
    if (stats && io_ok)
        print_stats(s->stats, seconds_since(start));
    int result = io_ok ? (s->stats.errors ? 1 : 0) : 2;
    free(s);
    return result;

usage:
    fputs("usage: ndmcp [--chunk-spec N|rand:SEED:MAX] [--stats] [FILE|-]\n", stderr);
    return 2;
}
