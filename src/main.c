#define _POSIX_C_SOURCE 200809L
#include "mpstream.h"

#include <errno.h>
#include <stdbool.h>
#include <string.h>
#include <unistd.h>

enum { READ_CAPACITY = 65536, MAX_REQUEST = 16777216 };

typedef struct {
    FILE *file;
    size_t width;
    size_t random_width;
    uint64_t random_state;
    bool failed;
} Source;

static size_t read_input(void *context, unsigned char *out, size_t capacity)
{
    Source *source = context;
    size_t width = source->width < capacity ? source->width : capacity;
    if (source->random_width) {
        source->random_state = source->random_state * UINT64_C(6364136223846793005) + 1;
        size_t bound = source->random_width < width ? source->random_width : width;
        width = 1 + (source->random_state >> 32) % bound;
    }
    ssize_t count;
    do {
        count = read(fileno(source->file), out, width);
    } while (count < 0 && errno == EINTR);
    if (count < 0) {
        source->failed = true;
        return 0;
    }
    return (size_t)count;
}

static bool decimal(const char *text, uint64_t *value)
{
    uint64_t number = 0;
    if (!*text) return false;
    for (; *text; ++text) {
        if (*text < '0' || *text > '9') return false;
        unsigned digit = (unsigned)(*text - '0');
        if (number > (UINT64_MAX - digit) / 10) return false;
        number = number * 10 + digit;
    }
    *value = number;
    return true;
}

static bool request_width(const char *text, size_t *width)
{
    uint64_t limit;
    if (!decimal(text, &limit) || limit == 0 || limit > MAX_REQUEST) return false;
    *width = (size_t)limit;
    return true;
}

static int usage(void)
{
    fputs("usage: mpstream parse FILE [--chunk-size N] [--rand-chunk SEED MAX]\n"
          "       mpstream bench\n", stderr);
    return 2;
}

void report_error(Output *output, uint16_t id, const char *code)
{
    fprintf(output->file, "{\"stream\":%u,\"type\":\"error\",\"code\":\"%s\"}\n",
            (unsigned)id, code);
    ++output->count;
    output->rejected = 1;
}

void report_fin(Output *output, uint16_t id)
{
    fprintf(output->file, "{\"stream\":%u,\"type\":\"fin\"}\n", (unsigned)id);
    ++output->count;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "bench")) return replay();
    if (argc < 3 || strcmp(argv[1], "parse")) return usage();

    Source source = { .width = READ_CAPACITY };
    bool explicit_width = false;
    for (int i = 3; i < argc; ++i) {
        if (!strcmp(argv[i], "--chunk-size") && i + 1 < argc && !explicit_width) {
            if (!request_width(argv[++i], &source.width)) return usage();
            explicit_width = true;
        } else if (!strcmp(argv[i], "--rand-chunk") && i + 2 < argc && !source.random_width) {
            if (!decimal(argv[++i], &source.random_state)) return usage();
            if (!request_width(argv[++i], &source.random_width)) return usage();
            if (!explicit_width) source.width = source.random_width;
        } else {
            return usage();
        }
    }

    source.file = !strcmp(argv[2], "-") ? stdin : fopen(argv[2], "rb");
    if (!source.file) {
        perror(argv[2]);
        return 2;
    }
    static unsigned char output_buffer[32768];
    setvbuf(stdout, (char *)output_buffer, _IOFBF, sizeof output_buffer);
    Output output = { .file = stdout };
    size_t capacity = source.width < READ_CAPACITY ? source.width : READ_CAPACITY;
    int status = parse_input(read_input, &source, capacity, &output);
    if (source.file != stdin) fclose(source.file);
    if (fflush(stdout) == EOF || ferror(stdout) || source.failed || status == 2) {
        fputs("mpstream: read, write or allocation failure\n", stderr);
        return 2;
    }
    return status;
}
