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
    CHANNELS = 65536,
    WIRE_HEADER = 10,
    HEADER_LIMIT = 8192,
    BODY_LIMIT = 65536,
    BLOCK_LIMIT = 65536,
    ATTR_LIMIT = 64,
    TAG_LIMIT = 512
};

static const uint64_t FNV_BASIS = UINT64_C(14695981039346656037);
static const uint64_t FNV_PRIME = UINT64_C(1099511628211);
static const char OPEN_TAG[] = "<artifact";
static const char CLOSE_TAG[] = "</artifact>";
static const char JSON_TYPE[] = "application/json; charset=utf-8";

typedef struct {
    unsigned char *data;
    uint32_t size, capacity;
} Buffer;

typedef struct {
    const unsigned char *begin, *end;
} Span;

typedef enum { MODE_HEADER, MODE_BODY } ChannelMode;
typedef enum { HDR_START, HDR_NAME, HDR_OWS, HDR_VALUE } HeaderState;
typedef enum { FIELD_UNKNOWN, FIELD_LENGTH, FIELD_TYPE } HeaderField;

typedef struct Channel {
    Buffer body;
    Buffer text;
    Buffer tag;
    ChannelMode mode;
    HeaderState hstate;
    HeaderField field;
    bool after_cr;
    bool maybe_length_name, maybe_type_name;
    uint32_t name_len, header_bytes;
    bool has_length, has_type;
    uint32_t body_length, body_received;
    uint32_t value_len, value_trim;
    bool value_bad, value_terminal, type_matches;
    bool line_pending;
    bool length_over_limit, leading_zero;
    uint32_t pending_length;
    bool in_artifact, in_open_tag, escaped;
    uint32_t id_off, id_len, kind_off, kind_len;
    uint64_t artifact_hash, artifact_bytes;
} Channel;

typedef struct {
    uint64_t input_bytes, packets, frames, text, artifact, rpc, eof, errors;
} Stats;

typedef struct {
    Channel *channel[CHANNELS];
    bool muted[CHANNELS];
    unsigned char header[WIRE_HEADER];
    size_t header_size;
    uint32_t remaining;
    unsigned id;
    bool fin, stopped;
    Stats stats;
} Stream;

typedef struct {
    const unsigned char *pos, *end;
} Json;

typedef struct {
    Span type, text, method, params;
    Span type_view, text_view, method_view;
    Buffer type_owned, text_owned, method_owned;
} Fields;

static void free_fields(Fields *fields);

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
    if (size > UINT32_MAX - buf->size) {
        fputs("input size exceeds address space\n", stderr);
        exit(2);
    }
    uint32_t need = buf->size + (uint32_t)size;
    if (need > buf->capacity) {
        uint32_t capacity = buf->capacity;
        if (!capacity)
            capacity = need;
        while (capacity < need) {
            if (capacity > UINT32_MAX / 2u) {
                capacity = need;
                break;
            }
            capacity *= 2;
        }
        unsigned char *grown = realloc(buf->data, capacity);
        if (!grown) {
            fputs("allocation failed\n", stderr);
            exit(2);
        }
        buf->data = grown;
        buf->capacity = capacity;
    }
    memcpy(buf->data + buf->size, data, size);
    buf->size = need;
}

static uint64_t hash_bytes(uint64_t hash, const unsigned char *p, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        hash = (hash ^ p[i]) * FNV_PRIME;
    return hash;
}

static bool json_white(unsigned char ch)
{
    return ch == 32 || ch == 9 || ch == 13 || ch == 10;
}

static bool horizontal(unsigned char ch)
{
    return ch == 32 || ch == 9;
}

static unsigned char lower_char(unsigned char ch)
{
    return ch >= 65 && ch <= 90 ? (unsigned char)(ch + 32) : ch;
}

static void skip_space(Json *j)
{
    while (j->pos < j->end && json_white(*j->pos))
        ++j->pos;
}

static bool eat(Json *j, unsigned char ch)
{
    if (j->pos == j->end || *j->pos != ch)
        return false;
    ++j->pos;
    return true;
}

static void write_quoted(const unsigned char *p, size_t size)
{
    const unsigned char *end = p + size;
    const unsigned char *run = p;
    putchar(34);
    while (p < end) {
        unsigned char ch = *p;
        if (ch == 34 || ch == 92 || ch < 0x20) {
            fwrite(run, 1, (size_t)(p - run), stdout);
            if (ch == 34 || ch == 92) {
                putchar(92);
                putchar((int)ch);
            } else {
                printf("\\u%04x", (unsigned)ch);
            }
            run = p + 1;
        }
        ++p;
    }
    fwrite(run, 1, (size_t)(end - run), stdout);
    putchar(34);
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
    write_quoted(c->text.data, c->text.size);
    puts("}");
    c->text.size = 0;
    ++s->stats.text;
}

static void append_text(Channel *c, const unsigned char *p, size_t n)
{
    if (!n)
        return;
    if (c->in_artifact) {
        c->artifact_hash = hash_bytes(c->artifact_hash, p, n);
        c->artifact_bytes += n;
    } else {
        append(&c->text, p, n);
    }
}

static bool attr_char(unsigned char ch)
{
    return (ch >= 97 && ch <= 122) || (ch >= 65 && ch <= 90)
        || (ch >= 48 && ch <= 57) || ch == 95 || ch == 45 || ch == 46;
}

static bool parse_open_tag(Channel *c)
{
    const unsigned char *p = c->tag.data + sizeof(OPEN_TAG) - 1;
    const unsigned char *end = c->tag.data + c->tag.size - 1;
    bool have_id = false, have_kind = false;

    while (p < end) {
        while (p < end && horizontal(*p))
            ++p;
        if (p == end)
            break;

        const unsigned char *name = p;
        while (p < end && attr_char(*p))
            ++p;
        size_t name_len = (size_t)(p - name);
        bool is_id = name_len == 2 && !memcmp(name, "id", 2);
        bool is_kind = name_len == 4 && !memcmp(name, "kind", 4);
        if (!is_id && !is_kind)
            return false;
        if ((is_id && have_id) || (is_kind && have_kind))
            return false;

        while (p < end && horizontal(*p))
            ++p;
        if (p == end || *p++ != 61)
            return false;
        while (p < end && horizontal(*p))
            ++p;
        if (p == end || *p++ != 34)
            return false;

        const unsigned char *value = p;
        while (p < end && attr_char(*p))
            ++p;
        size_t value_len = (size_t)(p - value);
        if (!value_len || value_len > ATTR_LIMIT || p == end || *p++ != 34)
            return false;

        if (is_id) {
            c->id_off = (size_t)(value - c->tag.data);
            c->id_len = value_len;
            have_id = true;
        } else {
            c->kind_off = (size_t)(value - c->tag.data);
            c->kind_len = value_len;
            have_kind = true;
        }
    }
    return have_id && have_kind;
}

static void emit_artifact(Stream *s, unsigned id, Channel *c)
{
    printf("{\"chan\":%u,\"type\":\"artifact\",\"id\":\"%.*s\",\"kind\":\"%.*s\","
           "\"bytes\":%" PRIu64 ",\"hash\":\"%016" PRIx64 "\"}\n",
           id, (int)c->id_len, c->tag.data + c->id_off,
           (int)c->kind_len, c->tag.data + c->kind_off,
           c->artifact_bytes, c->artifact_hash);
    ++s->stats.artifact;
    c->in_artifact = false;
    c->in_open_tag = false;
    c->tag.size = 0;
}

static bool ensure_tag(Channel *c)
{
    if (!c->tag.data) {
        c->tag.data = malloc(TAG_LIMIT);
        if (!c->tag.data) {
            fputs("allocation failed\n", stderr);
            exit(2);
        }
        c->tag.capacity = TAG_LIMIT;
    }
    return true;
}

static bool scan_delta(Stream *s, unsigned id, Channel *c,
                       const unsigned char *p, size_t n)
{
    const unsigned char *end = p + n;

    while (p < end) {
        unsigned char ch = *p;

        if (c->in_open_tag) {
            if (c->tag.size >= TAG_LIMIT)
                return false;
            ensure_tag(c);
            c->tag.data[c->tag.size++] = ch;
            ++p;
            if (ch != 62)
                continue;
            if (!parse_open_tag(c))
                return false;
            emit_text(s, id, c);
            c->in_open_tag = false;
            c->artifact_hash = FNV_BASIS;
            c->artifact_bytes = 0;
            c->tag.size = 0;
            /* Keep the opening tag in tag.data for id/kind spans. */
            continue;
        }

        if (c->tag.size) {
            if (c->tag.size == sizeof(OPEN_TAG) - 1
                && !memcmp(c->tag.data, OPEN_TAG, sizeof(OPEN_TAG) - 1)) {
                if (c->in_artifact)
                    return false;
                if (!horizontal(ch) && ch != 62) {
                    append_text(c, c->tag.data, c->tag.size);
                    c->tag.size = 0;
                    continue;
                }
                ensure_tag(c);
                c->in_open_tag = true;
                c->in_artifact = true;
                c->tag.data[c->tag.size++] = ch;
                ++p;
                if (ch == 62)
                    return false;
                continue;
            }

            bool open_more = c->tag.size < sizeof(OPEN_TAG) - 1
                && !memcmp(c->tag.data, OPEN_TAG, c->tag.size)
                && OPEN_TAG[c->tag.size] == ch;
            bool close_more = c->tag.size < sizeof(CLOSE_TAG) - 1
                && !memcmp(c->tag.data, CLOSE_TAG, c->tag.size)
                && CLOSE_TAG[c->tag.size] == ch;
            if (!open_more && !close_more) {
                append_text(c, c->tag.data, c->tag.size);
                c->tag.size = 0;
                continue;
            }

            ensure_tag(c);
            c->tag.data[c->tag.size++] = ch;
            ++p;
            if (c->tag.size == sizeof(CLOSE_TAG) - 1) {
                if (!c->in_artifact)
                    return false;
                emit_artifact(s, id, c);
            }
            continue;
        }

        if (c->escaped) {
            c->escaped = false;
            if (ch == 60 || ch == 92)
                append_text(c, p++, 1);
            else
                append_text(c, (const unsigned char *)"\\", 1);
            continue;
        }

        if (ch == 60) {
            ensure_tag(c);
            c->tag.data[c->tag.size++] = ch;
            ++p;
        } else if (ch == 92) {
            c->escaped = true;
            ++p;
        } else {
            append_text(c, p++, 1);
        }
    }
    return true;
}

static unsigned utf8_width(const unsigned char *p, const unsigned char *end)
{
    unsigned char byte = *p;
    unsigned width = byte < 0x80 ? 1 : byte < 0xc2 ? 0 : byte < 0xe0 ? 2
                                            : byte < 0xf0 ? 3 : byte < 0xf5 ? 4 : 0;
    if (!width || (size_t)(end - p) < width)
        return 0;
    if ((byte == 0xe0 && p[1] < 0xa0) || (byte == 0xed && p[1] >= 0xa0)
        || (byte == 0xf0 && p[1] < 0x90) || (byte == 0xf4 && p[1] >= 0x90))
        return 0;
    for (unsigned i = 1; i < width; ++i) {
        if ((p[i] & 0xc0) != 0x80)
            return 0;
    }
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
        if (ch >= 48 && ch <= 57)
            digit = ch - 48;
        else if ((ch | 32) >= 97 && (ch | 32) <= 102)
            digit = (ch | 32) - 97 + 10;
        else
            return false;
        *value = *value * 16 + digit;
    }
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

static bool json_string(Json *j, Buffer *decoded)
{
    if (!eat(j, 34))
        return false;

    while (j->pos < j->end) {
        unsigned char ch = *j->pos;
        if (ch == 34) {
            ++j->pos;
            return true;
        }
        if (ch < 0x20)
            return false;

        if (ch == 92) {
            ++j->pos;
            if (j->pos == j->end)
                return false;
            unsigned char esc = *j->pos++;
            uint32_t cp;
            switch (esc) {
            case 34: cp = 34; break;
            case 92: cp = 92; break;
            case 47: cp = 47; break;
            case 98: cp = 8; break;
            case 102: cp = 12; break;
            case 110: cp = 10; break;
            case 114: cp = 13; break;
            case 116: cp = 9; break;
            case 117:
                if (!hex4(j, &cp))
                    return false;
                if (cp >= 0xd800 && cp <= 0xdbff) {
                    Json next = *j;
                    uint32_t tail;
                    if (!eat(&next, 92) || !eat(&next, 117)
                        || !hex4(&next, &tail) || tail < 0xdc00 || tail > 0xdfff)
                        return false;
                    *j = next;
                    cp = 0x10000 + ((cp - 0xd800) << 10) + (tail - 0xdc00);
                } else if (cp >= 0xdc00 && cp <= 0xdfff) {
                    return false;
                }
                break;
            default:
                return false;
            }
            if (decoded)
                utf8_append(decoded, cp);
            continue;
        }

        unsigned width = utf8_width(j->pos, j->end);
        if (!width)
            return false;
        if (decoded)
            append(decoded, j->pos, width);
        j->pos += width;
    }
    return false;
}

static bool digit_here(Json *j)
{
    return j->pos < j->end && *j->pos >= 48 && *j->pos <= 57;
}

static bool json_number(Json *j)
{
    eat(j, 45);
    if (!eat(j, 48)) {
        if (!digit_here(j))
            return false;
        do {
            ++j->pos;
        } while (digit_here(j));
    }
    if (eat(j, 46)) {
        if (!digit_here(j))
            return false;
        do {
            ++j->pos;
        } while (digit_here(j));
    }
    if (eat(j, 101) || eat(j, 69)) {
        if (!eat(j, 43))
            eat(j, 45);
        if (!digit_here(j))
            return false;
        do {
            ++j->pos;
        } while (digit_here(j));
    }
    return true;
}

static bool literal(Json *j, const char *word, size_t len)
{
    if ((size_t)(j->end - j->pos) < len || memcmp(j->pos, word, len))
        return false;
    j->pos += len;
    return true;
}

static bool json_value(Json *j, unsigned depth);

static bool json_container(Json *j, unsigned depth, bool object)
{
    if (depth > 64)
        return false;
    unsigned char close = object ? 125 : 93;
    ++j->pos;
    skip_space(j);
    if (eat(j, close))
        return true;

    for (;;) {
        skip_space(j);
        if (object) {
            if (!json_string(j, NULL))
                return false;
            skip_space(j);
            if (!eat(j, 58))
                return false;
            skip_space(j);
        }
        if (!json_value(j, depth + 1))
            return false;
        skip_space(j);
        if (eat(j, close))
            return true;
        if (!eat(j, 44))
            return false;
    }
}

static bool json_value(Json *j, unsigned depth)
{
    if (j->pos == j->end)
        return false;
    switch (*j->pos) {
    case 123: return json_container(j, depth, true);
    case 91: return json_container(j, depth, false);
    case 34: return json_string(j, NULL);
    case 116: return literal(j, "true", 4);
    case 102: return literal(j, "false", 5);
    case 110: return literal(j, "null", 4);
    default: return json_number(j);
    }
}

static bool equals(const unsigned char *p, size_t n, const char *str)
{
    return strlen(str) == n && !memcmp(p, str, n);
}

static Span *field_slot(Fields *fields, const unsigned char *p, size_t size)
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

static bool decode_string(Span span, Buffer *decoded);
static bool decode_field(Span span, Span *view, Buffer *owned);

static bool json_document(Json *j, Fields *fields)
{
    skip_space(j);
    if (!eat(j, 123))
        return false;

    for (;;) {
        skip_space(j);
        if (eat(j, 125)) {
            skip_space(j);
            return j->pos == j->end;
        }

        Span key_span = { j->pos, 0 };
        if (!json_string(j, NULL))
            return false;
        key_span.end = j->pos;
        Span *slot;
        if (memchr(key_span.begin, 92,
                   (size_t)(key_span.end - key_span.begin))) {
            Buffer key = {0};
            Json key_json = { key_span.begin, key_span.end };
            if (!json_string(&key_json, &key) || key_json.pos != key_span.end)
                return false;
            slot = field_slot(fields, key.data, key.size);
            free(key.data);
        } else {
            slot = field_slot(fields, key_span.begin + 1,
                              (size_t)(key_span.end - key_span.begin - 2));
        }

        skip_space(j);
        if (!eat(j, 58))
            return false;
        skip_space(j);

        const unsigned char *value_start = j->pos;
        if (!json_value(j, 2))
            return false;
        if (slot) {
            if (slot->begin)
                return false;
            *slot = (Span){ value_start, j->pos };
            if (slot == &fields->type) {
                if (*value_start != 34
                    || !decode_field(*slot, &fields->type_view,
                                     &fields->type_owned))
                    return false;
            } else if (slot == &fields->text) {
                if (*value_start != 34
                    || !decode_field(*slot, &fields->text_view,
                                     &fields->text_owned))
                    return false;
            } else if (slot == &fields->method) {
                if (*value_start != 34
                    || !decode_field(*slot, &fields->method_view,
                                     &fields->method_owned))
                    return false;
            }
        }

        skip_space(j);
        if (eat(j, 125)) {
            skip_space(j);
            return j->pos == j->end;
        }
        if (!eat(j, 44))
            return false;
    }
}

static bool decode_string(Span span, Buffer *decoded)
{
    Json j = { span.begin, span.end };
    return json_string(&j, decoded) && j.pos == j.end;
}

static bool decode_field(Span span, Span *view, Buffer *owned)
{
    if (!memchr(span.begin, 92, span.end - span.begin)) {
        *view = (Span){ span.begin + 1, span.end - 1 };
        return true;
    }
    if (!decode_string(span, owned))
        return false;
    *view = (Span){ owned->data, owned->data + owned->size };
    return true;
}

static uint64_t params_hash(Span span)
{
    if (!span.begin)
        return hash_bytes(FNV_BASIS, (const unsigned char *)"null", 4);

    uint64_t hash = FNV_BASIS;
    const unsigned char *p = span.begin;
    while (p < span.end) {
        if (json_white(*p)) {
            ++p;
        } else if (*p == 34) {
            const unsigned char *start = p++;
            while (p < span.end) {
                if (*p == 34) {
                    ++p;
                    break;
                }
                if (*p == 92) {
                    ++p;
                    if (p == span.end)
                        return 0;
                }
                ++p;
            }
            hash = hash_bytes(hash, start, (size_t)(p - start));
        } else {
            hash = (hash ^ *p++) * FNV_PRIME;
        }
    }
    return hash;
}

static const char *dispatch(Stream *s, unsigned id, Channel *c,
                            const unsigned char *body, size_t length)
{
    Json j = { body, body + length };
    Fields fields = {0};
    if (!json_document(&j, &fields) || !fields.type.begin
        || *fields.type.begin != 34) {
        free_fields(&fields);
        return "ERR_JSON";
    }

    bool delta = equals(fields.type_view.begin, fields.type_view.end - fields.type_view.begin, "delta");
    bool rpc = equals(fields.type_view.begin, fields.type_view.end - fields.type_view.begin, "rpc");

    if (delta) {
        if (fields.text.begin && *fields.text.begin != 34) {
            free_fields(&fields);
            return "ERR_JSON";
        }
        if (fields.text.begin) {
            bool ok = scan_delta(s, id, c, fields.text_view.begin,
                                 (size_t)(fields.text_view.end - fields.text_view.begin));
            if (!ok) {
                free_fields(&fields);
                return "ERR_ARTIFACT";
            }
        }
        emit_text(s, id, c);
    } else if (rpc) {
        if (fields.method.begin && *fields.method.begin != 34) {
            free_fields(&fields);
            return "ERR_JSON";
        }
        Span method = { (const unsigned char *)"", (const unsigned char *)"" };
        if (fields.method.begin)
            method = fields.method_view;
        printf("{\"chan\":%u,\"type\":\"rpc\",\"method\":", id);
        write_quoted(method.begin, (size_t)(method.end - method.begin));
        printf(",\"params_hash\":\"%016" PRIx64 "\"}\n", params_hash(fields.params));
        ++s->stats.rpc;
    } else {
        free_fields(&fields);
        return "ERR_JSON";
    }

    free_fields(&fields);
    ++s->stats.frames;
    return NULL;
}

static void free_fields(Fields *fields)
{
    free(fields->type_owned.data);
    free(fields->text_owned.data);
    free(fields->method_owned.data);
}

static bool header_token(unsigned char ch)
{
    static const bool token[256] = {
        ['!'] = true, ['#'] = true, ['$'] = true, ['%'] = true,
        ['&'] = true, [39] = true, ['*'] = true, ['+'] = true,
        ['-'] = true, ['.'] = true, ['^'] = true, ['_'] = true,
        ['`'] = true, ['|'] = true, ['~'] = true,
        ['0'] = true, ['1'] = true, ['2'] = true, ['3'] = true,
        ['4'] = true, ['5'] = true, ['6'] = true, ['7'] = true,
        ['8'] = true, ['9'] = true,
        ['a'] = true, ['b'] = true, ['c'] = true, ['d'] = true,
        ['e'] = true, ['f'] = true, ['g'] = true, ['h'] = true,
        ['i'] = true, ['j'] = true, ['k'] = true, ['l'] = true,
        ['m'] = true, ['n'] = true, ['o'] = true, ['p'] = true,
        ['q'] = true, ['r'] = true, ['s'] = true, ['t'] = true,
        ['u'] = true, ['v'] = true, ['w'] = true, ['x'] = true,
        ['y'] = true, ['z'] = true,
        ['A'] = true, ['B'] = true, ['C'] = true, ['D'] = true,
        ['E'] = true, ['F'] = true, ['G'] = true, ['H'] = true,
        ['I'] = true, ['J'] = true, ['K'] = true, ['L'] = true,
        ['M'] = true, ['N'] = true, ['O'] = true, ['P'] = true,
        ['Q'] = true, ['R'] = true, ['S'] = true, ['T'] = true,
        ['U'] = true, ['V'] = true, ['W'] = true, ['X'] = true,
        ['Y'] = true, ['Z'] = true
    };
    return token[ch];
}

static void reset_frame(Channel *c)
{
    free(c->body.data);
    c->body = (Buffer){0};
    c->mode = MODE_HEADER;
    c->hstate = HDR_START;
    c->field = FIELD_UNKNOWN;
    c->after_cr = false;
    c->maybe_length_name = c->maybe_type_name = false;
    c->name_len = c->header_bytes = 0;
    c->has_length = c->has_type = false;
    c->body_length = c->body_received = 0;
    c->value_len = c->value_trim = 0;
    c->value_bad = c->value_terminal = false;
    c->type_matches = false;
    c->line_pending = false;
    c->length_over_limit = c->leading_zero = false;
    c->pending_length = 0;
}

static const char *finish_header_line(Channel *c)
{
    if (c->field == FIELD_LENGTH) {
        if (!c->value_trim || c->value_bad)
            return "ERR_LENGTH";
        if (c->has_length)
            return "ERR_LENGTH";
        if (c->length_over_limit || c->pending_length > BODY_LIMIT)
            return "ERR_BODY_LIMIT";
        c->body_length = c->pending_length;
        c->has_length = true;
    } else if (c->field == FIELD_TYPE) {
        if (c->value_bad || !c->type_matches
            || c->value_len != strlen(JSON_TYPE))
            return "ERR_HEADER";
        if (c->has_type)
            return "ERR_HEADER";
        c->has_type = true;
    }

    c->field = FIELD_UNKNOWN;
    c->hstate = HDR_START;
    c->line_pending = false;
    c->name_len = 0;
    c->maybe_length_name = c->maybe_type_name = false;
    c->value_len = c->value_trim = 0;
    c->value_bad = c->value_terminal = false;
    c->type_matches = false;
    c->length_over_limit = c->leading_zero = false;
    c->pending_length = 0;
    return NULL;
}

static const char *header_byte(Channel *c, unsigned char ch)
{
    if (++c->header_bytes > HEADER_LIMIT)
        return "ERR_HEADER";

    if (ch == 13) {
        c->after_cr = true;
        return NULL;
    }
    if (ch == 10) {
        if (!c->after_cr)
            return "ERR_HEADER";
        c->after_cr = false;
        if (!c->line_pending) {
            if (!c->has_length)
                return "ERR_LENGTH";
            c->mode = MODE_BODY;
            c->hstate = HDR_START;
            return NULL;
        }
        return finish_header_line(c);
    }
    if (c->after_cr)
        return "ERR_HEADER";

    switch (c->hstate) {
    case HDR_START:
        if (!header_token(ch))
            return "ERR_HEADER";
        c->maybe_length_name = lower_char(ch) == lower_char((unsigned char)"content-length"[0]);
        c->maybe_type_name = lower_char(ch) == lower_char((unsigned char)"content-type"[0]);
        c->name_len = 1;
        c->hstate = HDR_NAME;
        c->line_pending = true;
        return NULL;

    case HDR_NAME: {
        if (ch == 58) {
            if (c->maybe_length_name && c->name_len == strlen("content-length"))
                c->field = FIELD_LENGTH;
            else if (c->maybe_type_name && c->name_len == strlen("content-type"))
                c->field = FIELD_TYPE;
            else
                c->field = FIELD_UNKNOWN;
            c->hstate = HDR_OWS;
            c->value_len = c->value_trim = 0;
            c->value_bad = c->value_terminal = false;
            c->type_matches = true;
            c->pending_length = 0;
            c->length_over_limit = c->leading_zero = false;
            return NULL;
        }
        if (!header_token(ch))
            return "ERR_HEADER";
        if (c->name_len == UINT32_MAX)
            return "ERR_HEADER";
        if (c->maybe_length_name && c->name_len < strlen("content-length"))
            c->maybe_length_name = lower_char(ch) == lower_char((unsigned char)"content-length"[c->name_len]);
        else
            c->maybe_length_name = false;
        if (c->maybe_type_name && c->name_len < strlen("content-type"))
            c->maybe_type_name = lower_char(ch) == lower_char((unsigned char)"content-type"[c->name_len]);
        else
            c->maybe_type_name = false;
        ++c->name_len;
        return NULL;
    }

    case HDR_OWS:
        if (horizontal(ch))
            return NULL;
        c->value_terminal = false;
        c->hstate = HDR_VALUE;
        /* Fall through. */
    case HDR_VALUE:
        if (horizontal(ch)) {
            if (c->value_len == UINT32_MAX)
                return "ERR_HEADER";
            c->value_terminal = true;
            ++c->value_len;
            return NULL;
        }
        if (c->value_terminal) {
            if (c->field == FIELD_TYPE
                && c->value_len > 0
                && horizontal((unsigned char)JSON_TYPE[c->value_len - 1]))
                c->value_terminal = false;
            else
                return c->field == FIELD_LENGTH ? "ERR_LENGTH" : "ERR_HEADER";
        }
        if (ch < 0x20 || ch >= 0x7f)
            return "ERR_HEADER";
        if (c->field == FIELD_LENGTH) {
            if (ch < 48 || ch > 57 || (c->leading_zero && c->value_trim))
                c->value_bad = true;
            if (c->value_trim == 0 && ch == 48)
                c->leading_zero = true;
            if (!c->length_over_limit && !c->value_bad) {
                if (c->pending_length > BODY_LIMIT / 10u) {
                    c->length_over_limit = true;
                } else {
                    uint32_t next = c->pending_length * 10u
                                  + (uint32_t)(ch - 48);
                    if (next > BODY_LIMIT)
                        c->length_over_limit = true;
                    else
                        c->pending_length = next;
                }
            }
        } else if (c->field == FIELD_TYPE) {
            if (!c->value_terminal
                && (c->value_len >= strlen(JSON_TYPE)
                || lower_char(ch) != lower_char((unsigned char)JSON_TYPE[c->value_len])))
                c->type_matches = false;
        }
        if (c->value_len == UINT32_MAX)
            return "ERR_HEADER";
        ++c->value_len;
        c->value_trim = c->value_len;
        return NULL;

    }
    return "ERR_HEADER";
}

static const char *feed_inner(Stream *s, unsigned id, Channel *c,
                              const unsigned char *p, size_t size)
{
    const unsigned char *end = p + size;

    while (p < end || (c->mode == MODE_BODY && c->body_received == c->body_length)) {
        if (c->mode == MODE_BODY) {
            size_t remaining = c->body_length - c->body_received;
            if (remaining == 0) {
                const char *error = dispatch(s, id, c, c->body.data, c->body_length);
                if (error)
                    return error;
                reset_frame(c);
                continue;
            }

            size_t take = (size_t)(end - p);
            if (take > remaining)
                take = remaining;
            const unsigned char *source = NULL;

            if (c->body_received == 0 && take == remaining) {
                source = p;
            } else {
                if (!c->body.data) {
                    c->body.data = malloc(c->body_length ? c->body_length : 1);
                    if (!c->body.data) {
                        fputs("allocation failed\n", stderr);
                        exit(2);
                    }
                    c->body.capacity = c->body_length ? c->body_length : 1;
                }
                append(&c->body, p, take);
            }

            p += take;
            c->body_received += take;
            if (c->body_received < c->body_length)
                break;

            if (!source)
                source = c->body.data;
            const char *error = dispatch(s, id, c, source, c->body_length);
            if (error)
                return error;
            reset_frame(c);
            continue;
        }

        const char *error = header_byte(c, *p++);
        if (error)
            return error;
    }
    return NULL;
}

static void free_channel(Stream *s, unsigned id)
{
    Channel *c = s->channel[id];
    if (!c)
        return;
    free(c->body.data);
    free(c->text.data);
    free(c->tag.data);
    free(c);
    s->channel[id] = NULL;
}

static void finish_channel(Stream *s, unsigned id, bool send_eof)
{
    Channel *c = s->channel[id];
    if (!c)
        return;

    if (c->mode == MODE_BODY || c->header_bytes) {
        report_error(s, id, "ERR_INNER_TRUNCATED");
    } else if (c->in_artifact || c->in_open_tag) {
        report_error(s, id, "ERR_ARTIFACT");
    } else {
        if (c->tag.size)
            append_text(c, c->tag.data, c->tag.size);
        if (c->escaped)
            append_text(c, (const unsigned char *)"\\", 1);
        emit_text(s, id, c);
        if (send_eof) {
            printf("{\"chan\":%u,\"type\":\"eof\"}\n", id);
            ++s->stats.eof;
        }
    }
    free_channel(s, id);
}

static void packet_start(Stream *s)
{
    const unsigned char *h = s->header;
    s->id = ((unsigned)h[4] << 8) | h[5];
    if (h[0] != 77 || h[1] != 67) {
        report_error(s, s->id, "ERR_MAGIC");
        s->stopped = true;
        return;
    }
    if ((h[2] & ~1u) || h[3] != 0) {
        report_error(s, s->id, "ERR_FLAGS");
        s->stopped = true;
        return;
    }
    s->remaining = ((uint32_t)h[6] << 24) | ((uint32_t)h[7] << 16)
                 | ((uint32_t)h[8] << 8) | h[9];
    s->fin = (h[2] & 1u) != 0;
}

static void packet_done(Stream *s)
{
    ++s->stats.packets;
    s->header_size = 0;
    if (s->fin) {
        if (s->muted[s->id]) {
            s->muted[s->id] = false;
        } else {
            finish_channel(s, s->id, true);
        }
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

        if (!s->muted[s->id] && (take || s->fin)) {
            Channel *c = s->channel[s->id];
            if (!c) {
                c = allocate(sizeof(*c));
                c->mode = MODE_HEADER;
                c->hstate = HDR_START;
                s->channel[s->id] = c;
            }
            if (take) {
                const char *error = feed_inner(s, s->id, c, p, take);
                if (error) {
                    report_error(s, s->id, error);
                    free_channel(s, s->id);
                    s->muted[s->id] = true;
                }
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
        unsigned id = s->header_size >= 6
            ? ((unsigned)s->header[4] << 8) | s->header[5] : 0;
        report_error(s, id, "ERR_OUTER_TRUNCATED");
        s->stopped = true;
    }

    if (s->stopped) {
        for (unsigned id = 0; id < CHANNELS; ++id)
            free_channel(s, id);
        return;
    }

    for (unsigned id = 0; id < CHANNELS; ++id) {
        if (s->channel[id])
            finish_channel(s, id, false);
    }
}

static bool decimal(const char **p, uint64_t *n)
{
    const char *cur = *p;
    *n = 0;
    if (*cur < 48 || *cur > 57)
        return false;
    do {
        unsigned next = (unsigned)(*cur++ - 48);
        if (*n > (UINT64_MAX - next) / 10)
            return false;
        *n = *n * 10 + next;
    } while (*cur >= 48 && *cur <= 57);
    *p = cur;
    return true;
}

static bool read_spec(ReadSize *r, const char *spec)
{
    uint64_t limit;
    if (!strncmp(spec, "rand:", 5)) {
        spec += 5;
        if (!decimal(&spec, &r->seed) || *spec != 58)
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

static size_t next_read_size(ReadSize *r)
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
    return (double)(end.tv_sec - start.tv_sec)
        + (double)(end.tv_nsec - start.tv_nsec) / 1e9;
}

static void print_stats(const Stats *st, double seconds)
{
    struct rusage usage = {0};
    getrusage(RUSAGE_SELF, &usage);
    uint64_t peak = (uint64_t)usage.ru_maxrss;
#ifndef __APPLE__
    peak *= 1024;
#endif
    fprintf(stderr,
            "{\"seconds\":%.9f,\"max_rss\":%" PRIu64
            ",\"input_bytes\":%" PRIu64 ",\"packets\":%" PRIu64
            ",\"frames\":%" PRIu64 ",\"text\":%" PRIu64
            ",\"artifact\":%" PRIu64 ",\"rpc\":%" PRIu64
            ",\"eof\":%" PRIu64 ",\"errors\":%" PRIu64 "}\n",
            seconds, peak, st->input_bytes, st->packets, st->frames,
            st->text, st->artifact, st->rpc, st->eof, st->errors);
}

static bool process_input(Stream *s, int fd, ReadSize sizes)
{
    unsigned char input[BLOCK_LIMIT];
    for (;;) {
        ssize_t got = read(fd, input, next_read_size(&sizes));
        if (got < 0 && errno == EINTR)
            continue;
        if (got < 0)
            return false;
        if (!got)
            return true;
        s->stats.input_bytes += (uint64_t)got;
        feed_wire(s, input, (size_t)got);
        if (s->stopped)
            return true;
    }
}

int main(int argc, char **argv)
{
    const char *path = NULL;
    bool stats = false;
    ReadSize sizes = { BLOCK_LIMIT, 0, 0 };

    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--stats")) {
            stats = true;
        } else if (!strcmp(argv[i], "--chunk-spec")) {
            if (++i == argc || !read_spec(&sizes, argv[i]))
                goto usage;
        } else if (!path && (argv[i][0] != 45 || !strcmp(argv[i], "-"))) {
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

    static unsigned char output_buffer[BLOCK_LIMIT];
    setvbuf(stdout, (void *)output_buffer, _IOFBF, sizeof(output_buffer));

    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    Stream *s = allocate(sizeof(*s));
    bool io_ok = process_input(s, fd, sizes);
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
        print_stats(&s->stats, seconds_since(start));

    int result = io_ok ? (s->stats.errors ? 1 : 0) : 2;
    free(s);
    return result;

usage:
    fputs("usage: ndmcp [--chunk-spec N|rand:SEED:MAX] [--stats] [FILE|-]\n", stderr);
    return 2;
}
