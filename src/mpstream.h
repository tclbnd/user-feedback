#ifndef MPSTREAM_H
#define MPSTREAM_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

typedef size_t (*ReadBytes)(void *context, unsigned char *out, size_t capacity);

typedef struct {
    FILE *file;
    uint64_t count;
    int rejected;
} Output;

int parse_input(ReadBytes read_bytes, void *context, size_t capacity, Output *output);
void report_error(Output *output, uint16_t id, const char *code);
void report_fin(Output *output, uint16_t id);
int replay(void);

static inline uint16_t packet_id(const unsigned char *head)
{
    return (uint16_t)((unsigned)head[4] << 8 | head[5]);
}

static inline uint32_t packet_size(const unsigned char *head)
{
    return (uint32_t)head[6] << 24 | (uint32_t)head[7] << 16 |
           (uint32_t)head[8] << 8 | head[9];
}

#endif
