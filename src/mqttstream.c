#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static unsigned u16(const uint8_t *p) {
    return ((unsigned)p[0] << 8) | p[1];
}

static int varint(const uint8_t **p, const uint8_t *end, unsigned *value) {
    *value = 0;
    for (unsigned shift = 0; shift < 28 && *p < end; shift += 7) {
        unsigned byte = *(*p)++;
        *value |= (byte & 127u) << shift;
        if (!(byte & 128u)) return 1;
    }
    return 0;
}
static int packet(unsigned conn, unsigned fixed, const uint8_t *p, const uint8_t *end, int quiet) {
    size_t len = (size_t)(end - p);
    unsigned qos = (fixed >> 1) & 3, id = 0, props;
    switch (fixed >> 4) {
    case 1:
        if (len < 10) return 0;
        if (!quiet) printf("{\"conn\":%u,\"type\":\"connect\",\"keepalive\":%u,\"properties\":0}\n",
                           conn, u16(p + 8));
        return 1;
    case 3: {
        if (len < 2 || u16(p) > len - 2) return 0;
        p += 2 + u16(p);
        if (qos) {
            if (end - p < 2) return 0;
            id = u16(p);
            p += 2;
        }
        if (!varint(&p, end, &props) || props > (size_t)(end - p)) return 0;
        p += props;
        uint64_t hash = UINT64_C(0xcbf29ce484222325);
        for (const uint8_t *byte = p; byte < end; ++byte) {
            hash = (hash ^ *byte) * UINT64_C(0x100000001b3);
        }
        if (!quiet) printf("{\"conn\":%u,\"type\":\"publish\",\"qos\":%u,\"id\":%u,"
                           "\"properties\":0,\"bytes\":%zu,\"hash\":\"%016llx\"}\n",
                           conn, qos, id, (size_t)(end - p), (unsigned long long)hash);
        return 1;
    }
    case 8: {
        if (len < 2) return 0;
        id = u16(p);
        p += 2;
        if (!varint(&p, end, &props) || props > (size_t)(end - p)) return 0;
        p += props;
        unsigned topics = 0;
        while (end - p >= 3 && u16(p) <= (size_t)(end - p) - 3) {
            p += 3 + u16(p);
            ++topics;
        }
        if (!quiet) printf("{\"conn\":%u,\"type\":\"subscribe\",\"id\":%u,\"properties\":0,\"topics\":%u}\n",
                           conn, id, topics);
        return 1;
    }
    case 12:
        if (!quiet) printf("{\"conn\":%u,\"type\":\"pingreq\"}\n", conn);
        return 1;
    case 14:
        if (!quiet) printf("{\"conn\":%u,\"type\":\"disconnect\",\"reason\":%u,\"properties\":0}\n",
                           conn, len ? (unsigned)*p : 0);
        return 1;
    default:
        return 0;
    }
}

static const char *replay(const uint8_t *p, const uint8_t *end, int quiet, size_t *events) {
    while (p < end) {
        if (end - p < 8) return "TRUNCATED_FRAME";
        if (p[0] != 'M' || p[1] != 'Q') return "BAD_MAGIC";
        if ((p[2] & ~1u) || p[3]) return "BAD_OUTER_FLAGS";
        unsigned fin = p[2] & 1u, conn = u16(p + 4), length = u16(p + 6);
        if (conn >= 64) return "BAD_CONN";
        p += 8;
        if (length > (size_t)(end - p)) return "TRUNCATED_FRAME";

        const uint8_t *frame_end = p + length;
        while (p < frame_end) {
            unsigned fixed = *p++, remaining;
            if (!varint(&p, frame_end, &remaining) || remaining > (size_t)(frame_end - p)) break;
            *events += packet(conn, fixed, p, p + remaining, quiet);
            p += remaining;
        }
        p = frame_end;
        if (fin) {
            if (!quiet) printf("{\"conn\":%u,\"type\":\"fin\"}\n", conn);
            ++*events;
        }
    }
    return NULL;
}
static int parse(FILE *input, size_t block) {
    size_t used = 0, capacity = block, events = 0;
    uint8_t *archive = malloc(capacity);
    if (!archive) return 1;
    const char *error = NULL;
    for (;;) {
        if (capacity - used < block) {
            uint8_t *grown = capacity <= SIZE_MAX / 2 ? realloc(archive, capacity * 2) : NULL;
            if (!grown) {
                error = "READ_ERROR";
                break;
            }
            archive = grown;
            capacity *= 2;
        }
        size_t got = fread(archive + used, 1, block, input);
        used += got;
        if (got < block) {
            if (ferror(input)) error = "READ_ERROR";
            break;
        }
    }
    if (!error) error = replay(archive, archive + used, 0, &events);
    free(archive);
    if (error) printf("{\"type\":\"frame_error\",\"code\":\"%s\"}\n", error);
    return error != NULL;
}

static double now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}
static int bench(void) {
    enum { FRAMES = 2048, PAYLOAD = 16384, STRIDE = 8 + PAYLOAD };
    double start = now();
    uint8_t *archive = malloc(FRAMES * STRIDE);
    if (!archive) return 1;
    for (unsigned i = 0; i < FRAMES; ++i) {
        uint8_t header[] = {'M', 'Q', 0, 0, 0, i % 64, PAYLOAD >> 8, 0,
                            0x30, 0xfd, 0x7f, 0, 1, 'a', 0};
        uint8_t *frame = archive + i * STRIDE;
        memcpy(frame, header, sizeof header);
        memset(frame + sizeof header, 'x', STRIDE - sizeof header);
    }
    size_t events = 0;
    const char *error = replay(archive, archive + FRAMES * STRIDE, 1, &events);
    double elapsed = now() - start;
    free(archive);
    int ok = !error && events == FRAMES;
    printf("{\"ok\":%s,\"bytes\":%u,\"events\":%zu,\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           ok ? "true" : "false", (unsigned)(FRAMES * PAYLOAD), events, elapsed, 32.0 / elapsed);
    return !ok;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return bench();
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        unsigned long block = 65536;
        if (argc == 5 && strcmp(argv[3], "--chunk-size") == 0) block = strtoul(argv[4], NULL, 10);
        else if (argc == 6 && strcmp(argv[3], "--rand-chunk") == 0) block = strtoul(argv[5], NULL, 10);
        else if (argc != 3) block = 0;
        if (block && block <= 65536) {
            FILE *input = strcmp(argv[2], "-") == 0 ? stdin : fopen(argv[2], "rb");
            if (!input) {
                perror(argv[2]);
                return 1;
            }
            int status = parse(input, block);
            if (input != stdin) fclose(input);
            return status;
        }
    }
    fputs("usage: mqttstream parse <capture|-> [--chunk-size N | --rand-chunk SEED MAX] | bench\n", stderr);
    return 1;
}
