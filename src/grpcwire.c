#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#include "grpcwire.h"

#include <ctype.h>
#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

enum { HEADER = 10, STREAMS = 65536, BLOCK = 65536, SIZES = 4096 };
enum { FIN = 1, PACKED_FLAG = 2 };

typedef struct {
    Stream *streams[STREAMS];
    Text text;
    bool rejected[STREAMS];
    unsigned char header[HEADER];
    uint32_t remaining;
    unsigned used, id, flags;
    bool stop;
    uint64_t bytes, frames, finished, messages, errors;
} Engine;

typedef struct {
    size_t sizes[SIZES], count, index, maximum;
    uint64_t random;
    bool explicit_sizes;
} Chunks;

static const char *error_name(Error error) {
    static const char *const names[] = {
        "OK", "ERR_MAGIC", "ERR_FRAME_HEADER", "ERR_TRUNCATED_FRAME",
        "ERR_FLAGS", "ERR_VARINT", "ERR_FIELD", "ERR_WIRE", "ERR_LENGTH",
        "ERR_DEPTH", "ERR_UTF8", "ERR_CITE", "ERR_TRUNCATED_MESSAGE",
        "ERR_MSG_LIMIT"
    };
    return names[error];
}

static void discard(Engine *e, unsigned id) {
    if (e->streams[id])
        text_start(&e->text);
    free(e->streams[id]);
    e->streams[id] = NULL;
}

static void reject(Engine *e, unsigned id, Error error) {
    if (id == STREAMS) {
        printf("{\"type\":\"error\",\"stream\":null,\"code\":\"%s\"}\n", error_name(error));
        e->stop = true;
    } else {
        if (e->rejected[id])
            return;
        printf("{\"type\":\"error\",\"stream\":%u,\"code\":\"%s\"}\n", id, error_name(error));
        e->rejected[id] = true;
        discard(e, id);
    }
    ++e->errors;
}

static void finish(Engine *e, unsigned id) {
    Stream *s = e->streams[id];
    if (!s)
        return;
    Error error = stream_end(s);
    if (error != OK) {
        reject(e, id, error);
        return;
    }
    const Text *t = s->text;
    printf("{\"type\":\"stream\",\"stream\":%u,\"messages\":%" PRIu64
           ",\"values\":%" PRIu64 ",\"text_bytes\":%" PRIu64 ",\"cites\":%" PRIu64
           ",\"text_hash\":\"%016" PRIx64 "\",\"cite_hash\":\"%016" PRIx64
           "\",\"value_hash\":\"%016" PRIx64 "\"}\n",
           id, s->messages, s->values, t->bytes, t->cites, t->hash,
           t->cite_hash, s->value_hash);
    ++e->finished;
    e->messages += s->messages;
    discard(e, id);
}

static uint32_t be32(const unsigned char *data) {
    return (uint32_t)data[0] << 24 | (uint32_t)data[1] << 16 |
           (uint32_t)data[2] << 8 | data[3];
}

static bool frame_start(Engine *e) {
    const unsigned char *h = e->header;
    e->used = 0;
    if (h[0] != 'G' || h[1] != 'W') {
        reject(e, STREAMS, ERR_MAGIC);
        return true;
    }
    ++e->frames;
    e->id = (unsigned)h[4] << 8 | h[5];
    e->flags = h[2];
    e->remaining = be32(h + 6);
    if (!e->rejected[e->id] && !e->streams[e->id]) {
        Stream *s = malloc(sizeof *s);
        if (!s)
            return false;
        stream_start(s);
        s->text = &e->text;
        e->streams[e->id] = s;
    }
    return true;
}

static void frame_end(Engine *e) {
    if (e->flags & FIN)
        finish(e, e->id);
}

static bool transport(Engine *e, const unsigned char *data, size_t size,
                      unsigned char **record) {
    while (size && !e->stop) {
        if (e->remaining == 0) {
            size_t take = HEADER - e->used;
            if (take > size)
                take = size;
            memcpy(e->header + e->used, data, take);
            e->used += (unsigned)take;
            data += take;
            size -= take;
            if (e->used != HEADER)
                break;
            if (!frame_start(e))
                return false;
            if (!e->remaining && !e->stop)
                frame_end(e);
        } else {
            size_t take = e->remaining;
            if (take > size)
                take = size;
            memcpy(*record, data, take);
            Stream *s = e->streams[e->id];
            if (s) {
                Error error = stream_input(s, *record, take);
                if (error == OK && (s->in_message || s->size_used))
                    error = ERR_TRUNCATED_MESSAGE;
                if (error != OK)
                    reject(e, e->id, error);
            }
            *record += take;
            data += take;
            size -= take;
            e->remaining -= (uint32_t)take;
            if (!e->remaining)
                frame_end(e);
        }
    }
    return true;
}

static void end_input(Engine *e) {
    if (e->stop)
        return;
    if (e->remaining) {
        reject(e, e->id, ERR_TRUNCATED_FRAME);
    } else if (e->used) {
        unsigned id = e->used >= 6 && e->header[0] == 'G' && e->header[1] == 'W'
            ? (unsigned)e->header[4] << 8 | e->header[5] : STREAMS;
        reject(e, id, ERR_FRAME_HEADER);
    }
    if (!e->stop)
        for (unsigned id = 0; id < STREAMS; ++id)
            finish(e, id);
}

static bool decimal(const char *s, const char **end, uint64_t *value) {
    if (*s < '0' || *s > '9')
        return false;
    *value = 0;
    do {
        unsigned digit = (unsigned)(*s++ - '0');
        if (*value > (UINT64_MAX - digit) / 10)
            return false;
        *value = *value * 10 + digit;
    } while (*s >= '0' && *s <= '9');
    *end = s;
    return true;
}

static bool chunk_file(Chunks *c, const char *path) {
    FILE *file = fopen(path, "r");
    if (!file)
        return false;
    unsigned value = 0;
    bool pending = false;
    bool ok = true;
    for (int byte; (byte = fgetc(file)) != EOF;) {
        if (byte >= '0' && byte <= '9') {
            value = value * 10 + (unsigned)(byte - '0');
            if (value > BLOCK) {
                ok = false;
                break;
            }
            pending = true;
        } else if (!isspace(byte)) {
            ok = false;
            break;
        } else if (pending) {
            if (!value || c->count == SIZES) {
                ok = false;
                break;
            }
            c->sizes[c->count++] = value;
            value = 0;
            pending = false;
        }
    }
    if (ok && pending) {
        if (!value || c->count == SIZES)
            ok = false;
        else
            c->sizes[c->count++] = value;
    }
    ok = ok && !ferror(file) && c->count != 0;
    fclose(file);
    return ok;
}

static bool chunk_spec(Chunks *c, const char *spec) {
    uint64_t value;
    const char *end;
    c->explicit_sizes = true;
    if (!strncmp(spec, "file:", 5))
        return chunk_file(c, spec + 5);
    if (!strncmp(spec, "rand:", 5)) {
        if (!decimal(spec + 5, &end, &c->random) || *end != ':' ||
            !decimal(end + 1, &end, &value) || *end || !value || value > BLOCK)
            return false;
        c->maximum = (size_t)value;
        return true;
    }
    if (!decimal(spec, &end, &value) || *end || !value || value > BLOCK)
        return false;
    c->sizes[0] = (size_t)value;
    c->count = 1;
    return true;
}

static size_t next_chunk(Chunks *c) {
    if (c->maximum) {
        c->random = c->random * UINT64_C(6364136223846793005) + 1;
        return 1 + (c->random >> 32) % c->maximum;
    }
    size_t size = c->sizes[c->index++];
    if (c->index == c->count)
        c->index = 0;
    return size;
}

typedef struct InputBlock {
    struct InputBlock *next;
    size_t size;
    unsigned char data[BLOCK];
} InputBlock;

static void release_blocks(InputBlock *block) {
    while (block) {
        InputBlock *next = block->next;
        free(block);
        block = next;
    }
}

static bool collect(FILE *input, InputBlock **head, size_t *size) {
    InputBlock **tail = head;
    do {
        InputBlock *block = malloc(sizeof *block);
        if (!block)
            return false;
        block->next = NULL;
        block->size = 0;
        *tail = block;
        tail = &block->next;
        while (block->size < BLOCK && !feof(input) && !ferror(input)) {
            if (fread(block->data + block->size, 1, 1, input) != 1)
                break;
            ++block->size;
        }
        if (*size > SIZE_MAX - block->size)
            return false;
        *size += block->size;
    } while (!feof(input) && !ferror(input));
    return !ferror(input);
}

static bool replay(Engine *e, FILE *input, Chunks *c) {
    InputBlock *head = NULL;
    size_t size = 0;
    if (!collect(input, &head, &size)) {
        release_blocks(head);
        return false;
    }
    if (!size) {
        release_blocks(head);
        return true;
    }

    unsigned char *joined = malloc(size);
    unsigned char *frames = malloc(size);
    bool ok = joined && frames;
    if (ok) {
        size_t offset = 0;
        for (InputBlock *block = head; block; block = block->next) {
            memcpy(joined + offset, block->data, block->size);
            offset += block->size;
        }
        e->bytes = size;
        unsigned char *record = frames;
        offset = 0;
        while (offset < size && !e->stop) {
            size_t take = c->explicit_sizes ? next_chunk(c) : size - offset;
            if (take > size - offset)
                take = size - offset;
            if (!transport(e, joined + offset, take, &record)) {
                ok = false;
                break;
            }
            offset += take;
        }
    }
    free(frames);
    free(joined);
    release_blocks(head);
    return ok;
}

static int usage(void) {
    fputs("usage: grpcwire [--chunk-spec SIZE|rand:SEED:MAX|file:PATH] [--stats] [FILE|-]\n",
          stderr);
    return 2;
}

static double elapsed(struct timespec start, struct timespec end) {
    return (double)(end.tv_sec - start.tv_sec) +
           (double)(end.tv_nsec - start.tv_nsec) / 1000000000.0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    Chunks chunks = {.sizes = {BLOCK}, .count = 1};
    bool stats = false;
    const char *path = NULL;
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--stats") && !stats) {
            stats = true;
        } else if (!strcmp(argv[i], "--chunk-spec") && !chunks.explicit_sizes) {
            if (++i == argc)
                return usage();
            chunks.count = 0;
            if (!chunk_spec(&chunks, argv[i]))
                return usage();
        } else if (!path && (argv[i][0] != '-' || !strcmp(argv[i], "-"))) {
            path = argv[i];
        } else {
            return usage();
        }
    }

    FILE *input = path && strcmp(path, "-") ? fopen(path, "rb") : stdin;
    if (!input) {
        perror("grpcwire input");
        return 2;
    }
    Engine *engine = calloc(1, sizeof *engine);
    if (!engine) {
        fputs("grpcwire: memory allocation failed\n", stderr);
        if (input != stdin)
            fclose(input);
        return 2;
    }

    text_start(&engine->text);
    struct timespec start = {0}, end = {0};
    clock_gettime(CLOCK_MONOTONIC, &start);
    bool io_ok = replay(engine, input, &chunks);
    if (io_ok)
        end_input(engine);
    if (input != stdin && fclose(input))
        io_ok = false;
    if (fflush(stdout) || ferror(stdout))
        io_ok = false;
    clock_gettime(CLOCK_MONOTONIC, &end);

    if (io_ok && stats) {
        struct rusage usage_info = {0};
        getrusage(RUSAGE_SELF, &usage_info);
        uint64_t rss = (uint64_t)usage_info.ru_maxrss;
#ifndef __APPLE__
        rss *= 1024;
#endif
        double seconds = elapsed(start, end);
        fprintf(stderr,
                "{\"seconds\":%.9f,\"max_rss\":%" PRIu64 ",\"input_bytes\":%" PRIu64
                ",\"frames\":%" PRIu64 ",\"streams\":%" PRIu64 ",\"messages\":%" PRIu64
                ",\"errors\":%" PRIu64 "}\n",
                seconds, rss, engine->bytes, engine->frames, engine->finished,
                engine->messages, engine->errors);
    }
    if (!io_ok)
        fputs("grpcwire: input, output, or memory failure\n", stderr);
    int status = io_ok ? (engine->errors != 0) : 2;
    for (unsigned id = 0; id < STREAMS; ++id)
        discard(engine, id);
    free(engine);
    return status;
}
