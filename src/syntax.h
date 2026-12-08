#ifndef RESP_SYNTAX_H
#define RESP_SYNTAX_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

typedef struct {
    unsigned char *data;
    size_t size, capacity;
} Bytes;

bool bytes_append(Bytes *b, const void *data, size_t size);
void write_string(FILE *file, const unsigned char *p, size_t n);

typedef struct {
    unsigned char left, low, high;
} Utf8;

bool utf8_byte(Utf8 *u, unsigned char c);

typedef enum { JSON_OK, JSON_INVALID, JSON_MEMORY } JsonResult;

typedef struct {
    Bytes stack, compact;
    uint64_t hash;
    unsigned value, digits;
    unsigned char inline_stack[32];
    unsigned char lex, number, literal, offset;
    bool in_string, retain, root, surrogate;
} Json;

void json_start(Json *j, bool retain);
JsonResult json_byte(Json *j, unsigned char c);
bool json_complete(const Json *j);
void json_dispose(Json *j);

#endif
