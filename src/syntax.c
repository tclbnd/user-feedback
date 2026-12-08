#include "syntax.h"

#include <stdlib.h>
#include <string.h>

bool bytes_append(Bytes *b, const void *data, size_t size)
{
    if (size == 0) return true;
    if (size > SIZE_MAX - b->size) return false;
    size_t needed = b->size + size;
    if (needed > b->capacity) {
        size_t room = b->capacity ? b->capacity : 64;
        while (room < needed) {
            if (room > SIZE_MAX / 2) {
                room = needed;
                break;
            }
            room *= 2;
        }
        void *next = realloc(b->data, room);
        if (!next) return false;
        b->data = next;
        b->capacity = room;
    }
    memcpy(b->data + b->size, data, size);
    b->size = needed;
    return true;
}

void write_string(FILE *file, const unsigned char *p, size_t n)
{
    fputc('"', file);
    for (size_t i = 0; i < n; ++i) {
        unsigned c = p[i];
        if (c < 0x20) fprintf(file, "\\u%04x", c);
        else if (c == '"' || c == '\\') fprintf(file, "\\%c", (int)c);
        else fprintf(file, "%.*s", 1, (const char *)p + i);
    }
    fputc('"', file);
}

bool utf8_byte(Utf8 *u, unsigned char c)
{
    if (u->left) {
        if (c < u->low || c > u->high) return false;
        --u->left;
        u->low = 0x80;
        u->high = 0xbf;
        return true;
    }
    if (c < 0x80) return true;
    u->low = 0x80;
    u->high = 0xbf;
    if (c >= 0xc2 && c <= 0xdf) u->left = 1;
    else if (c >= 0xe0 && c <= 0xef) {
        u->left = 2;
        if (c == 0xe0) u->low = 0xa0;
        if (c == 0xed) u->high = 0x9f;
    } else if (c >= 0xf0 && c <= 0xf4) {
        u->left = 3;
        if (c == 0xf0) u->low = 0x90;
        if (c == 0xf4) u->high = 0x8f;
    } else return false;
    return true;
}

enum { KEY_FIRST = 1, KEY, COLON, OBJECT_VALUE, OBJECT_AFTER,
       ARRAY_FIRST, ARRAY_VALUE, ARRAY_AFTER };
enum { READY, STRING, ESCAPE, HEX, NUMBER, LITERAL };
enum { SIGN, ZERO, WHOLE, DOT, FRACTION, EXP, EXP_SIGN, EXP_DIGITS };

static unsigned char *stack_data(Json *j)
{
    return j->stack.data ? j->stack.data : j->inline_stack;
}

static JsonResult push(Json *j, unsigned char state)
{
    if (!j->stack.data) {
        if (j->stack.size < sizeof j->inline_stack) {
            j->inline_stack[j->stack.size++] = state;
            return JSON_OK;
        }
        j->stack.size = 0;
        if (!bytes_append(&j->stack, j->inline_stack, sizeof j->inline_stack))
            return JSON_MEMORY;
    }
    return bytes_append(&j->stack, &state, 1) ? JSON_OK : JSON_MEMORY;
}

void json_start(Json *j, bool retain)
{
    j->stack.size = 0;
    j->compact.size = 0;
    j->hash = UINT64_C(0xcbf29ce484222325);
    j->lex = READY;
    j->offset = 0;
    j->root = false;
    j->in_string = false;
    j->retain = retain;
    j->surrogate = false;
}

void json_dispose(Json *j)
{
    free(j->stack.data);
    free(j->compact.data);
}

static bool space(unsigned char c)
{
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

static bool digit(unsigned char c)
{
    return c >= '0' && c <= '9';
}

static int hex_digit(unsigned char c)
{
    if (digit(c)) return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool number_end(unsigned char n)
{
    return n == ZERO || n == WHOLE || n == FRACTION || n == EXP_DIGITS;
}

/* Returns 0 when the same byte belongs to the enclosing value. */
static int number_byte(Json *j, unsigned char c)
{
    switch (j->number) {
    case SIGN:
        if (!digit(c)) return -1;
        j->number = c == '0' ? ZERO : WHOLE;
        return 1;
    case ZERO:
    case WHOLE:
    case FRACTION:
        if (digit(c)) return j->number == ZERO ? -1 : 1;
        if (c == '.' && j->number != FRACTION) j->number = DOT;
        else if (c == 'e' || c == 'E') j->number = EXP;
        else return 0;
        return 1;
    case DOT:
        if (!digit(c)) return -1;
        j->number = FRACTION;
        return 1;
    case EXP:
        if (c == '+' || c == '-') {
            j->number = EXP_SIGN;
            return 1;
        }
        /* A digit can appear immediately after the exponent marker. */
        /* fall through */
    case EXP_SIGN:
        if (!digit(c)) return -1;
        j->number = EXP_DIGITS;
        return 1;
    default:
        return digit(c) ? 1 : 0;
    }
}

static JsonResult string_byte(Json *j, unsigned char c)
{
    switch (j->lex) {
    case STRING:
        if (c < 0x20) return JSON_INVALID;
        if (c == '"') {
            if (j->surrogate) return JSON_INVALID;
            j->lex = READY;
            j->in_string = false;
        } else if (c == '\\') {
            j->lex = ESCAPE;
        } else if (j->surrogate) {
            return JSON_INVALID;
        }
        return JSON_OK;
    case ESCAPE:
        if (c == 'u') {
            j->value = j->digits = 0;
            j->lex = HEX;
            return JSON_OK;
        }
        if (j->surrogate) return JSON_INVALID;
        if (c && strchr("\"\\/bfnrt", c)) {
            j->lex = STRING;
            return JSON_OK;
        }
        return JSON_INVALID;
    default: {
        int n = hex_digit(c);
        if (n < 0) return JSON_INVALID;
        j->value = j->value * 16 + (unsigned)n;
        if (++j->digits != 4) return JSON_OK;
        j->lex = STRING;
        if (j->value >= 0xd800 && j->value <= 0xdbff) {
            if (j->surrogate) return JSON_INVALID;
            j->surrogate = true;
        } else if (j->value >= 0xdc00 && j->value <= 0xdfff) {
            if (!j->surrogate) return JSON_INVALID;
            j->surrogate = false;
        } else if (j->surrogate) {
            return JSON_INVALID;
        }
        return JSON_OK;
    }
    }
}

static void start_string(Json *j)
{
    j->lex = STRING;
    j->in_string = true;
}

static JsonResult start_value(Json *j, unsigned char c)
{
    if (c == '{') return push(j, KEY_FIRST);
    if (c == '[') return push(j, ARRAY_FIRST);
    if (c == '"') start_string(j);
    else if (c == '-' || digit(c)) {
        j->lex = NUMBER;
        j->number = c == '-' ? SIGN : c == '0' ? ZERO : WHOLE;
    } else if (c == 't' || c == 'f' || c == 'n') {
        j->lex = LITERAL;
        j->literal = c;
        j->offset = 1;
    } else return JSON_INVALID;
    return JSON_OK;
}

static JsonResult structure(Json *j, unsigned char c)
{
    if (!j->stack.size) {
        if (j->root || c != '{') return JSON_INVALID;
        j->root = true;
        return push(j, KEY_FIRST);
    }
    unsigned char *top = stack_data(j) + j->stack.size - 1;
    switch (*top) {
    case KEY_FIRST:
        if (c == '}') {
            --j->stack.size;
            return JSON_OK;
        }
        /* fall through */
    case KEY:
        if (c != '"') return JSON_INVALID;
        *top = COLON;
        start_string(j);
        return JSON_OK;
    case COLON:
        if (c != ':') return JSON_INVALID;
        *top = OBJECT_VALUE;
        return JSON_OK;
    case OBJECT_VALUE:
        *top = OBJECT_AFTER;
        return start_value(j, c);
    case OBJECT_AFTER:
        if (c == '}') --j->stack.size;
        else if (c == ',') *top = KEY;
        else return JSON_INVALID;
        return JSON_OK;
    case ARRAY_FIRST:
        if (c == ']') {
            --j->stack.size;
            return JSON_OK;
        }
        /* fall through */
    case ARRAY_VALUE:
        *top = ARRAY_AFTER;
        return start_value(j, c);
    default:
        if (c == ']') --j->stack.size;
        else if (c == ',') *top = ARRAY_VALUE;
        else return JSON_INVALID;
        return JSON_OK;
    }
}

JsonResult json_byte(Json *j, unsigned char c)
{
    JsonResult result = JSON_OK;
    if (j->in_string) result = string_byte(j, c);
    else if (j->lex == LITERAL) {
        const char *word = j->literal == 't' ? "true" : j->literal == 'f' ? "false" : "null";
        if (c != (unsigned char)word[j->offset]) return JSON_INVALID;
        if (!word[++j->offset]) j->lex = READY;
    } else {
        if (j->lex == NUMBER) {
            int consumed = number_byte(j, c);
            if (consumed < 0) return JSON_INVALID;
            if (consumed > 0) goto store;
            if (!number_end(j->number)) return JSON_INVALID;
            j->lex = READY;
        }
        if (space(c)) return JSON_OK;
        result = structure(j, c);
    }
    if (result != JSON_OK) return result;
store:
    j->hash = (j->hash ^ c) * UINT64_C(0x100000001b3);
    if (j->retain && !bytes_append(&j->compact, &c, 1)) return JSON_MEMORY;
    return JSON_OK;
}

bool json_complete(const Json *j)
{
    return j->root && j->stack.size == 0 && j->lex == READY;
}
