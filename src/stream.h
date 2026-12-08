#ifndef RESP_STREAM_H
#define RESP_STREAM_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

typedef struct Parser Parser;

Parser *parser_new(FILE *output);
void parser_feed(Parser *p, const unsigned char *data, size_t n);
int parser_end(Parser *p);
uint64_t parser_events(const Parser *p);
void parser_free(Parser *p);

#endif
