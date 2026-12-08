#ifndef MP_SYNTAX_H
#define MP_SYNTAX_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define FNV_START UINT64_C(0xcbf29ce484222325)

static inline uint64_t fnv_byte(uint64_t hash, unsigned char byte)
{
    return (hash ^ byte) * UINT64_C(0x100000001b3);
}

void write_string(FILE *file, const unsigned char *p, size_t n);

typedef struct {
    unsigned char left, low, high;
} Utf8;

bool utf8_byte(Utf8 *u, unsigned char c);

static inline void utf8_reset(Utf8 *u)
{
    u->left = u->low = u->high = 0;
}

typedef enum { JSON_OK, JSON_INVALID, JSON_DEPTH } JsonResult;
typedef struct {
    uint64_t hash;
    unsigned value, digits, depth;
    unsigned char stack[64];
    unsigned char lex, number, literal, offset;
    bool in_string, root;
} Json;

void json_start(Json *j);
JsonResult json_byte(Json *j, unsigned char c);
bool json_complete(const Json *j);

#endif
