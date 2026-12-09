#ifndef GRPCWIRE_H
#define GRPCWIRE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define HASH_START UINT64_C(0xcbf29ce484222325)
#define HASH_FACTOR UINT64_C(0x100000001b3)
#define MAX_DEPTH 128

typedef enum {
    OK, ERR_MAGIC, ERR_FRAME_HEADER, ERR_TRUNCATED_FRAME, ERR_FLAGS,
    ERR_VARINT, ERR_FIELD, ERR_WIRE, ERR_LENGTH, ERR_DEPTH, ERR_UTF8,
    ERR_CITE, ERR_TRUNCATED_MESSAGE, ERR_MSG_LIMIT
} Error;

typedef struct {
    uint64_t hash, bytes, cites, cite_hash, ref_hash, body_hash;
    unsigned tag, matched, utf_left, utf_low, utf_high;
    unsigned char utf_pending[4];
    unsigned utf_used;
    bool utf_c2, has_ref, in_cite, after_cr, body_after_cr;
} Text;

typedef enum { KEY, VAR, SIZE, WORD, TEXT, BYTES, PACKED } WireState;

typedef struct {
    Text *text;
    uint64_t messages, values, value_hash, value;
    uint32_t offset, ends[MAX_DEPTH + 1], data_end, message_size, field;
    unsigned depth, size_used, var_used, word_used;
    bool in_message;
    WireState state;
} Stream;

static inline uint64_t hash_byte(uint64_t hash, unsigned byte) {
    return (hash ^ byte) * HASH_FACTOR;
}

static inline uint64_t hash_word(uint64_t hash, uint64_t word) {
    for (unsigned i = 0; i < 8; ++i) {
        hash = hash_byte(hash, word & 255);
        word >>= 8;
    }
    return hash;
}

void text_start(Text *text);
Error text_input(Text *text, const unsigned char *data, size_t size);
void text_fragment(Text *text);
Error text_end(Text *text);
void stream_start(Stream *stream);
Error stream_input(Stream *stream, const unsigned char *data, size_t size);
Error stream_end(Stream *stream);

#endif
