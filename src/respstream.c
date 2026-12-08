#define _POSIX_C_SOURCE 200809L

#include "stream.h"
#include "syntax.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum { DEFAULT_READ = 65536, MAX_READ = 16 * 1024 * 1024,
       MIB = 1024 * 1024, BENCH_BYTES = 32 * MIB, FRAME_HEADER = 10 };

typedef struct {
    size_t bound, maximum;
    uint64_t random;
} Reading;

static bool decimal(const char *arg, uint64_t *value)
{
    uint64_t n = 0;
    if (!*arg) return false;
    for (; *arg; ++arg) {
        if (*arg < '0' || *arg > '9') return false;
        unsigned digit = (unsigned)(*arg - '0');
        if (n > (UINT64_MAX - digit) / 10) return false;
        n = n * 10 + digit;
    }
    *value = n;
    return true;
}

static size_t next_read(Reading *r)
{
    if (!r->maximum) return r->bound ? r->bound : DEFAULT_READ;
    uint64_t x = r->random;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    r->random = x;
    size_t n = (size_t)(x % r->maximum) + 1;
    return r->bound && n > r->bound ? r->bound : n;
}

static bool parse_options(Reading *r, int argc, char **argv)
{
    for (int i = 0; i < argc;) {
        uint64_t size, seed;
        if (!strcmp(argv[i], "--chunk-size") && !r->bound && argc - i >= 2 &&
            decimal(argv[i + 1], &size) && size && size <= MAX_READ) {
            r->bound = (size_t)size;
            i += 2;
        } else if (!strcmp(argv[i], "--rand-chunk") && !r->maximum && argc - i >= 3 &&
                   decimal(argv[i + 1], &seed) && decimal(argv[i + 2], &size) &&
                   size && size <= MAX_READ) {
            r->random = seed ? seed : UINT64_C(0x9e3779b97f4a7c15);
            r->maximum = (size_t)size;
            i += 3;
        } else return false;
    }
    return true;
}

typedef struct {
    Bytes data, windows;
    bool keep_windows;
} Capture;

static bool remember(void *context, const unsigned char *data, size_t n)
{
    Capture *c = context;
    return bytes_append(&c->data, data, n) &&
           (!c->keep_windows || bytes_append(&c->windows, &n, sizeof n));
}

static void capture_free(Capture *c)
{
    free(c->data.data);
    free(c->windows.data);
}

static int replay_capture(const Capture *c, Parser *p)
{
    if (!c->data.size) return parser_end(p);
    unsigned char *joined = malloc(c->data.size);
    if (!joined) {
        fputs("respstream: memory allocation failed\\n", stderr);
        return 2;
    }
    memcpy(joined, c->data.data, c->data.size);
    if (!c->keep_windows) parser_feed(p, joined, c->data.size);
    else {
        size_t offset = 0;
        for (size_t i = 0; i < c->windows.size; i += sizeof(size_t)) {
            size_t n;
            memcpy(&n, c->windows.data + i, sizeof n);
            parser_feed(p, joined + offset, n);
            offset += n;
        }
    }
    free(joined);
    return parser_end(p);
}

static int parse_input(const char *path, Reading reading)
{
    int fd = strcmp(path, "-") == 0 ? STDIN_FILENO : open(path, O_RDONLY);
    if (fd < 0) {
        perror(path);
        return 2;
    }
    size_t capacity = reading.maximum ? reading.maximum : DEFAULT_READ;
    if (reading.bound && (!reading.maximum || reading.bound < capacity))
        capacity = reading.bound;
    unsigned char *data = malloc(capacity);
    Parser *parser = parser_new(stdout);
    Capture capture = {.keep_windows = reading.bound || reading.maximum};
    int status = 2;
    if (data && parser) {
        for (;;) {
            ssize_t n = read(fd, data, next_read(&reading));
            if (n > 0) {
                if (remember(&capture, data, (size_t)n)) continue;
                fputs("respstream: memory allocation failed\\n", stderr);
                break;
            }
            if (!n) {
                status = replay_capture(&capture, parser);
                break;
            }
            if (errno == EINTR) continue;
            perror("read");
            break;
        }
    } else fputs("respstream: memory allocation failed\\n", stderr);
    if (fflush(stdout) == EOF || ferror(stdout)) {
        perror("stdout");
        status = 2;
    }
    if (fd != STDIN_FILENO) close(fd);
    if (parser) parser_free(parser);
    capture_free(&capture);
    free(data);
    return status;
}

static unsigned char *header(unsigned char *out, unsigned id, unsigned flags, uint32_t n)
{
    const unsigned char bytes[FRAME_HEADER] = {
        'R', 'S', (unsigned char)flags, 0, (unsigned char)(id >> 8), (unsigned char)id,
        (unsigned char)(n >> 24), (unsigned char)(n >> 16),
        (unsigned char)(n >> 8), (unsigned char)n
    };
    memcpy(out, bytes, sizeof bytes);
    return out + sizeof bytes;
}

static unsigned char *frame(unsigned char *out, unsigned id, unsigned flags,
                            const void *body, uint32_t n)
{
    unsigned char *start = header(out, id, flags, n);
    memcpy(start, body, n);
    return start + n;
}

static size_t build_group(unsigned char *out)
{
    static const char start[] = "$?\r\n;12\r\nhead<tool_ca\r\n";
    static const char end[] = ";26\r\nll>{\"n\":1}</tool_call>tail\r\n;0\r\n";
    unsigned char *next = frame(out, 5, 0, "+head", 5);
    next = frame(next, 65535, 1, "+right\r\n", 8);
    next = frame(next, 5, 1, ":42\r\n", 5);
    unsigned char tool[sizeof start + sizeof end - 2];
    memcpy(tool, start, sizeof start - 1);
    memcpy(tool + sizeof start - 1, end, sizeof end - 1);
    next = frame(next, 5, 1, tool, sizeof tool);
    const char reply[] = "=12\r\ntxt:\xe4\xbd\xa0\xf0\x9f\x9a\x80!\r\n";
    next = frame(next, 65535, 1, reply, sizeof reply - 1);
    for (unsigned id = 12; id < 20; ++id) {
        unsigned char body[8 + 8 * (6 + 448 + 2) + 4 + 32];
        unsigned char *p = body;
        memcpy(p, ">2\r\n$?\r\n", 8);
        p += 8;
        for (unsigned chunk = 0; chunk < 8; ++chunk) {
            memcpy(p, ";448\r\n", 6);
            p += 6;
            memset(p, (int)('a' + id - 12 + chunk), 448);
            p += 448;
            memcpy(p, "\r\n", 2);
            p += 2;
        }
        const char end_line[] = ";0\r\n+status\r\n";
        memcpy(p, end_line, sizeof end_line - 1);
        p += sizeof end_line - 1;
        next = frame(next, id, 3, body, (uint32_t)(p - body));
    }
    return (size_t)(next - out);
}

typedef bool (*Replay)(void *context, const unsigned char *data, size_t n);

static bool corpus(uint64_t n, Replay replay, void *context)
{
    unsigned char group[32768];
    size_t width = build_group(group);
    while (n >= width && (n == width || n - width >= FRAME_HEADER + 3)) {
        if (!replay(context, group, width)) return false;
        n -= width;
    }
    if (n) {
        size_t text = (size_t)n - FRAME_HEADER - 3;
        unsigned char *body = header(group, 0, 1, (uint32_t)(text + 3));
        body[0] = '+';
        memset(body + 1, 'x', text);
        memcpy(body + 1 + text, "\r\n", 2);
        if (!replay(context, group, (size_t)n)) return false;
    }
    return true;
}

static double elapsed(struct timespec start, struct timespec end)
{
    return (double)(end.tv_sec - start.tv_sec) + (double)(end.tv_nsec - start.tv_nsec) / 1e9;
}

static int bench(uint64_t size)
{
    struct timespec start, end;
    char *events_data = NULL;
    size_t events_size = 0;
    FILE *log = open_memstream(&events_data, &events_size);
    Parser *p = log ? parser_new(log) : NULL;
    if (!p) {
        if (log) fclose(log);
        free(events_data);
        fputs("respstream: memory allocation failed\\n", stderr);
        return 2;
    }
    Capture capture = {0};
    int status = 2;
    if (clock_gettime(CLOCK_MONOTONIC, &start) == 0) {
        if (corpus(size, remember, &capture)) status = replay_capture(&capture, p);
        else fputs("respstream: memory allocation failed\\n", stderr);
        if (fflush(log) == EOF || ferror(log)) status = 2;
        if (clock_gettime(CLOCK_MONOTONIC, &end) != 0) {
            perror("clock_gettime");
            status = 2;
        }
    } else perror("clock_gettime");
    uint64_t events = parser_events(p);
    parser_free(p);
    capture_free(&capture);
    if (fclose(log) == EOF) status = 2;
    free(events_data);
    if (status == 2) return status;
    double seconds = elapsed(start, end);
    if (seconds <= 0) seconds = 1e-9;
    printf("{\"bytes\":%" PRIu64 ",\"events\":%" PRIu64 ",\"seconds\":%.9f,\"mb_s\":%.3f}\n",
           size, events, seconds, ((double)size / MIB) / seconds);
    return status;
}

int main(int argc, char **argv)
{
    if (argc >= 3 && !strcmp(argv[1], "parse")) {
        Reading reading = {0};
        if (parse_options(&reading, argc - 3, argv + 3)) return parse_input(argv[2], reading);
    }
    if (argc >= 2 && !strcmp(argv[1], "bench")) {
        uint64_t bytes = BENCH_BYTES;
        if (argc == 2 || (argc == 4 && !strcmp(argv[2], "--bytes") &&
                         decimal(argv[3], &bytes) && bytes >= FRAME_HEADER + 3))
            return bench(bytes);
    }
    fputs("usage: respstream parse <input.bin> [--chunk-size N] [--rand-chunk SEED MAX]\n"
          "       respstream bench [--bytes N]\n", stderr);
    return 2;
}
