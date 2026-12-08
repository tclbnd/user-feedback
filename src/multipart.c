#include "multipart.h"
#include "syntax.h"

#include <inttypes.h>
#include <stdlib.h>
#include <string.h>

enum { MAX_TOKEN = 70, MAX_LEVELS = 17, MAX_LINE = 1024, TEXT_BYTES = 4096 };
enum Phase { DECLARATION, DECLARATION_END, EDGE, HEADERS, BODY, DONE };
enum Scan { DATA, CR, AFTER_BREAK, MAYBE_EDGE, EDGE_CR };
enum Media { PLAIN, ATTACHMENT, GROUP, OTHER };

typedef struct {
    char name[MAX_TOKEN + 1];
    size_t size;
} Boundary;

typedef struct {
    Utf8 utf8;
    Json json;
    unsigned char bytes[TEXT_BYTES];
    size_t size, opening, closing;
    bool tool;
} Text;

typedef struct {
    uint64_t hash, bytes;
    unsigned char group[4];
    unsigned used;
    bool sealed;
} Attachment;

struct Multipart {
    enum Phase phase;
    enum Scan scan;
    enum Media media;
    Boundary stack[MAX_LEVELS], child;
    unsigned depth;
    char line[MAX_LINE + 1];
    size_t line_size;
    bool line_cr, seen_type, encoded, after_child;
    unsigned char edge[MAX_TOKEN + 4];
    size_t edge_size, part_bytes;
    union {
        Text text;
        Attachment attachment;
    } leaf;
};

static const char opening[] = "<tool_call>";
static const char closing[] = "</tool_call>";

Multipart *multipart_open(void)
{
    return calloc(1, sizeof(Multipart));
}

void multipart_drop(Multipart *message)
{
    free(message);
}

static void flush_text(Text *text, Output *out, uint16_t id)
{
    if (!text->size) return;
    fprintf(out->file, "{\"stream\":%u,\"type\":\"text\",\"content\":", (unsigned)id);
    write_string(out->file, text->bytes, text->size);
    fputs("}\n", out->file);
    ++out->count;
    text->size = 0;
}

static void plain_byte(Text *text, Output *out, uint16_t id, unsigned char byte)
{
    if (byte < 0x80 || byte >= 0xc0) {
        size_t width = byte < 0x80 ? 1 : byte < 0xe0 ? 2 : byte < 0xf0 ? 3 : 4;
        if (width > sizeof text->bytes - text->size) flush_text(text, out, id);
    }
    text->bytes[text->size++] = byte;
}

static const char *text_feed(Text *text, Output *out, uint16_t id,
                             const unsigned char *data, size_t size)
{
    for (size_t i = 0; i < size; ++i) {
        unsigned char byte = data[i];
        if (!utf8_byte(&text->utf8, byte)) return "ERR_UTF8";
        if (text->tool) {
            if (text->closing || byte == '<') {
                if (byte != (unsigned char)closing[text->closing]) return "ERR_JSON";
                if (++text->closing != sizeof closing - 1) continue;
                if (!json_complete(&text->json)) return "ERR_JSON";
                fprintf(out->file, "{\"stream\":%u,\"type\":\"tool_call\","
                        "\"params_hash\":\"%016" PRIx64 "\"}\n",
                        (unsigned)id, text->json.hash);
                ++out->count;
                text->tool = false;
                text->closing = 0;
            } else {
                JsonResult result = json_byte(&text->json, byte);
                if (result == JSON_DEPTH) return "ERR_JSON_DEPTH";
                if (result != JSON_OK) return "ERR_JSON";
            }
            continue;
        }
        if (byte == (unsigned char)opening[text->opening]) {
            if (++text->opening != sizeof opening - 1) continue;
            flush_text(text, out, id);
            json_start(&text->json);
            text->tool = true;
            text->opening = 0;
        } else {
            for (size_t j = 0; j < text->opening; ++j)
                plain_byte(text, out, id, (unsigned char)opening[j]);
            text->opening = 0;
            if (byte == '<') text->opening = 1;
            else plain_byte(text, out, id, byte);
        }
    }
    return NULL;
}

/* A zero entry marks a byte outside the alphabet. */
static const unsigned char base64_codes[256] = {
    ['A'] = 1, ['B'] = 2, ['C'] = 3, ['D'] = 4, ['E'] = 5, ['F'] = 6, ['G'] = 7, ['H'] = 8,
    ['I'] = 9, ['J'] = 10, ['K'] = 11, ['L'] = 12, ['M'] = 13, ['N'] = 14, ['O'] = 15, ['P'] = 16,
    ['Q'] = 17, ['R'] = 18, ['S'] = 19, ['T'] = 20, ['U'] = 21, ['V'] = 22, ['W'] = 23, ['X'] = 24,
    ['Y'] = 25, ['Z'] = 26, ['a'] = 27, ['b'] = 28, ['c'] = 29, ['d'] = 30, ['e'] = 31, ['f'] = 32,
    ['g'] = 33, ['h'] = 34, ['i'] = 35, ['j'] = 36, ['k'] = 37, ['l'] = 38, ['m'] = 39, ['n'] = 40,
    ['o'] = 41, ['p'] = 42, ['q'] = 43, ['r'] = 44, ['s'] = 45, ['t'] = 46, ['u'] = 47, ['v'] = 48,
    ['w'] = 49, ['x'] = 50, ['y'] = 51, ['z'] = 52, ['0'] = 53, ['1'] = 54, ['2'] = 55, ['3'] = 56,
    ['4'] = 57, ['5'] = 58, ['6'] = 59, ['7'] = 60, ['8'] = 61, ['9'] = 62, ['+'] = 63, ['/'] = 64,
};

static inline uint64_t full_group(uint64_t hash, unsigned a, unsigned b,
                                  unsigned c, unsigned d)
{
    hash = fnv_byte(hash, (unsigned char)((a << 2) | (b >> 4)));
    hash = fnv_byte(hash, (unsigned char)((b << 4) | (c >> 2)));
    return fnv_byte(hash, (unsigned char)((c << 6) | d));
}

static const char *attachment_feed(Attachment *part, const unsigned char *data, size_t size)
{
    uint64_t hash = part->hash;
    uint64_t bytes = part->bytes;
    while (size) {
        if (part->sealed) return "ERR_BASE64";
        while (!part->used && size >= 4) {
            unsigned a = base64_codes[data[0]], b = base64_codes[data[1]];
            unsigned c = base64_codes[data[2]], d = base64_codes[data[3]];
            if (!a || !b || !c || !d) break;
            hash = full_group(hash, a - 1, b - 1, c - 1, d - 1);
            bytes += 3;
            data += 4;
            size -= 4;
        }
        if (!size) break;
        unsigned char byte = *data++;
        --size;
        unsigned value = base64_codes[byte];
        if (!value && (byte != '=' || part->used < 2)) continue;
        part->group[part->used++] = value ? (unsigned char)(value - 1) : 64;
        if (part->used != 4) continue;

        unsigned a = part->group[0], b = part->group[1];
        unsigned c = part->group[2], d = part->group[3];
        if (d != 64) {
            hash = full_group(hash, a, b, c, d);
            bytes += 3;
        } else {
            part->sealed = true;
            hash = fnv_byte(hash, (unsigned char)((a << 2) | (b >> 4)));
            ++bytes;
            if (c != 64) {
                hash = fnv_byte(hash, (unsigned char)((b << 4) | (c >> 2)));
                ++bytes;
            }
        }
        part->used = 0;
    }
    part->hash = hash;
    part->bytes = bytes;
    return NULL;
}

static const char *payload(Multipart *m, Output *out, uint16_t id,
                           const unsigned char *data, size_t size)
{
    if (size > 1024 - m->part_bytes) return "ERR_PART_LIMIT";
    m->part_bytes += size;
    if (m->media == ATTACHMENT) return attachment_feed(&m->leaf.attachment, data, size);
    return text_feed(&m->leaf.text, out, id, data, size);
}

static const char *span(Multipart *m, Output *out, uint16_t id,
                        const unsigned char *data, size_t size)
{
    return payload(m, out, id, data, size);
}

static const char *line_break(Multipart *m, Output *out, uint16_t id)
{
    if (m->media == ATTACHMENT) return NULL;
    return payload(m, out, id, (const unsigned char *)"\r\n", 2);
}

static const char *end_leaf(Multipart *m, Output *out, uint16_t id)
{
    if (m->media == ATTACHMENT) {
        Attachment *part = &m->leaf.attachment;
        fprintf(out->file, "{\"stream\":%u,\"type\":\"attachment\",\"bytes\":%" PRIu64
                ",\"hash\":\"%016" PRIx64 "\"}\n", (unsigned)id, part->bytes, part->hash);
        ++out->count;
    } else {
        Text *text = &m->leaf.text;
        if (text->utf8.left) return "ERR_UTF8";
        if (text->tool) return "ERR_TOOL_UNCLOSED";
        for (size_t i = 0; i < text->opening; ++i)
            plain_byte(text, out, id, (unsigned char)opening[i]);
        flush_text(text, out, id);
    }
    return NULL;
}

static bool alpha(unsigned char c)
{
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

static bool digit(unsigned char c)
{
    return c >= '0' && c <= '9';
}

static bool token_char(unsigned char c)
{
    return alpha(c) || digit(c) || (c && strchr("!#$%&'*+-.^_`|~", c));
}

static bool set_boundary(Boundary *b, const char *word, size_t size)
{
    if (!size || size > MAX_TOKEN || word[size - 1] == ' ') return false;
    for (size_t i = 0; i < size; ++i) {
        unsigned char c = (unsigned char)word[i];
        if (!alpha(c) && !digit(c) && !(c && strchr("'()+_,-./:=? ", c))) return false;
    }
    memcpy(b->name, word, size);
    b->name[size] = 0;
    b->size = size;
    return true;
}

static unsigned char lower(unsigned char c)
{
    return c >= 'A' && c <= 'Z' ? (unsigned char)(c + ('a' - 'A')) : c;
}

static bool equal_word(const char *word, size_t size, const char *expected)
{
    if (strlen(expected) != size) return false;
    for (size_t i = 0; i < size; ++i)
        if (lower((unsigned char)word[i]) != (unsigned char)expected[i]) return false;
    return true;
}

static const char *skip_space(const char *p)
{
    while (*p == ' ' || *p == '\t') ++p;
    return p;
}

static const char *word_end(const char *p)
{
    while (token_char((unsigned char)*p)) ++p;
    return p;
}

static bool content_type(Multipart *m, const char *value)
{
    const char *slash = word_end(value);
    if (slash == value || *slash != '/') return false;
    const char *sub = slash + 1;
    const char *p = word_end(sub);
    if (p == sub) return false;
    if (equal_word(value, (size_t)(slash - value), "multipart")) {
        if (!equal_word(sub, (size_t)(p - sub), "mixed") &&
            !equal_word(sub, (size_t)(p - sub), "related")) return false;
        m->media = GROUP;
    } else {
        m->media = equal_word(value, (size_t)(slash - value), "text") &&
                   equal_word(sub, (size_t)(p - sub), "plain") ? PLAIN : OTHER;
    }
    p = skip_space(p);
    while (*p) {
        if (*p++ != ';') return false;
        const char *name = skip_space(p);
        const char *end = word_end(name);
        p = skip_space(end);
        if (end == name || *p++ != '=') return false;
        p = skip_space(p);
        bool quoted = *p == '"';
        const char *start;
        if (quoted) {
            start = ++p;
            while (*p && *p != '"') ++p;
            if (!*p) return false;
        } else {
            start = p;
            p = word_end(p);
            if (p == start) return false;
        }
        if (equal_word(name, (size_t)(end - name), "boundary")) {
            if (m->media != GROUP || m->child.size ||
                !set_boundary(&m->child, start, (size_t)(p - start))) return false;
        }
        if (quoted) ++p;
        p = skip_space(p);
    }
    return m->media != GROUP || m->child.size;
}

static const char *read_header(Multipart *m)
{
    char *line = m->line;
    const char *colon = word_end(line);
    if (colon == line || *colon != ':') return "ERR_HEADER";
    const char *value = skip_space(colon + 1);
    size_t name_size = (size_t)(colon - line);
    if (equal_word(line, name_size, "content-type")) {
        if (m->seen_type || !content_type(m, value)) return "ERR_HEADER";
        m->seen_type = true;
    } else if (equal_word(line, name_size, "content-transfer-encoding")) {
        const char *end = word_end(value);
        if (m->encoded || !equal_word(value, (size_t)(end - value), "base64") ||
            *skip_space(end)) return "ERR_HEADER";
        m->encoded = true;
    }
    return NULL;
}

static int delimiter(const Boundary *boundary, const unsigned char *line, size_t size)
{
    size_t body_end = boundary->size + 2;
    if (size < body_end || line[0] != '-' || line[1] != '-' ||
        memcmp(line + 2, boundary->name, boundary->size)) return 0;
    if (size >= body_end + 2 && line[body_end] == '-' && line[body_end + 1] == '-') return 2;
    return 1;
}

static void begin_headers(Multipart *m)
{
    m->phase = HEADERS;
    m->media = PLAIN;
    m->seen_type = m->encoded = false;
    m->child.size = 0;
}

static void take_delimiter(Multipart *m, int kind)
{
    if (kind == 1) begin_headers(m);
    else {
        m->phase = --m->depth ? EDGE : DONE;
        m->after_child = m->phase == EDGE;
    }
}

static const char *headers_done(Multipart *m)
{
    if (m->media == GROUP) {
        if (m->encoded) return "ERR_HEADER";
        if (m->depth == MAX_LEVELS) return "ERR_DEPTH";
        for (unsigned i = 0; i < m->depth; ++i)
            if (!strcmp(m->stack[i].name, m->child.name)) return "ERR_BOUNDARY";
        m->stack[m->depth++] = m->child;
        m->phase = EDGE;
        return NULL;
    }
    if (!m->encoded && m->media == OTHER) return "ERR_HEADER";
    m->phase = BODY;
    m->scan = DATA;
    m->edge_size = m->part_bytes = 0;
    if (m->encoded) {
        m->media = ATTACHMENT;
        m->leaf.attachment = (Attachment){ .hash = FNV_START };
    } else {
        m->leaf.text = (Text){0};
    }
    return NULL;
}

static const char *structure_line(Multipart *m)
{
    switch (m->phase) {
    case DECLARATION:
        if (m->line_size < 10 || memcmp(m->line, "Boundary: ", 10) ||
            !set_boundary(&m->stack[0], m->line + 10, m->line_size - 10))
            return "ERR_BOUNDARY";
        m->depth = 1;
        m->phase = DECLARATION_END;
        return NULL;
    case DECLARATION_END:
        if (m->line_size) return "ERR_BOUNDARY";
        m->phase = EDGE;
        return NULL;
    case EDGE: {
        bool optional_break = m->after_child && !m->line_size;
        m->after_child = false;
        if (optional_break) return NULL;
        int kind = delimiter(&m->stack[m->depth - 1],
                             (const unsigned char *)m->line, m->line_size);
        if (!kind) return "ERR_BOUNDARY";
        take_delimiter(m, kind);
        return NULL;
    }
    case HEADERS:
        return m->line_size ? read_header(m) : headers_done(m);
    default:
        return "ERR_MULTIPART_END";
    }
}

static const char *line_byte(Multipart *m, unsigned char byte)
{
    if (m->line_cr) {
        if (byte != '\n') return "ERR_CRLF";
        m->line_cr = false;
        m->line[m->line_size] = 0;
        const char *err = structure_line(m);
        m->line_size = 0;
        return err;
    }
    if (byte == '\r') {
        m->line_cr = true;
        return NULL;
    }
    if (byte == '\n') {
        m->line[m->line_size] = 0;
        const char *err = structure_line(m);
        m->line_size = 0;
        return err;
    }
    if ((byte < 0x20 && byte != '\t') || byte > 0x7e) return "ERR_HEADER";
    if (m->line_size == MAX_LINE) return "ERR_LINE_LIMIT";
    m->line[m->line_size++] = (char)byte;
    return NULL;
}

/* A completed candidate can also mark an ancestor ending before its child. */
static const char *complete_edge(Multipart *m, Output *out, uint16_t id)
{
    int kind = delimiter(&m->stack[m->depth - 1], m->edge, m->edge_size);
    if (kind) {
        const char *err = end_leaf(m, out, id);
        if (err) return err;
        take_delimiter(m, kind);
        return NULL;
    }
    for (unsigned i = 0; i + 1 < m->depth; ++i)
        if (delimiter(&m->stack[i], m->edge, m->edge_size)) return "ERR_BOUNDARY";
    const char *err = line_break(m, out, id);
    if (!err) err = payload(m, out, id, m->edge, m->edge_size);
    m->scan = AFTER_BREAK;
    return err;
}

static const char *body_span(Multipart *m, Output *out, uint16_t id,
                             const unsigned char **position, const unsigned char *end)
{
    const unsigned char *p = *position;
    const char *err = NULL;
    switch (m->scan) {
    case DATA: {
        const unsigned char *cr = memchr(p, '\r', (size_t)(end - p));
        const unsigned char *last = cr ? cr : end;
        err = span(m, out, id, p, (size_t)(last - p));
        if (cr) m->scan = CR;
        p = cr ? cr + 1 : end;
        break;
    }
    case CR:
        if (*p++ != '\n') return "ERR_CRLF";
        m->scan = AFTER_BREAK;
        break;
    case AFTER_BREAK:
        if (*p == '-') {
            m->edge[0] = *p++;
            m->edge_size = 1;
            m->scan = MAYBE_EDGE;
        } else {
            err = line_break(m, out, id);
            m->scan = DATA;
        }
        break;
    case MAYBE_EDGE:
        if (*p == '\r') {
            ++p;
            m->scan = EDGE_CR;
        } else if (*p == '\n' || m->edge_size == sizeof m->edge ||
                   (m->edge_size == 1 && *p != '-')) {
            err = line_break(m, out, id);
            if (!err) err = payload(m, out, id, m->edge, m->edge_size);
            m->scan = DATA;
        } else {
            m->edge[m->edge_size++] = *p++;
        }
        break;
    case EDGE_CR:
        if (*p++ != '\n') return "ERR_CRLF";
        err = complete_edge(m, out, id);
        break;
    }
    *position = p;
    return err;
}

const char *multipart_feed(Multipart *m, Output *out, uint16_t id,
                           const unsigned char *data, size_t size)
{
    const unsigned char *end = data + size;
    if (m->phase == BODY && m->scan == MAYBE_EDGE) {
        const char *err = line_break(m, out, id);
        if (!err) err = payload(m, out, id, m->edge, m->edge_size);
        if (err) return err;
        m->scan = DATA;
    }
    while (data != end) {
        if (m->phase == DONE) return "ERR_TRAILING_DATA";
        const char *err = m->phase == BODY ? body_span(m, out, id, &data, end) :
                          line_byte(m, *data++);
        if (err) return err;
    }
    return NULL;
}

const char *multipart_finish(const Multipart *m)
{
    if (m->phase == DONE) return NULL;
    if (m->line_cr || (m->phase == BODY && (m->scan == CR || m->scan == EDGE_CR)))
        return "ERR_CRLF";
    return "ERR_MULTIPART_END";
}
